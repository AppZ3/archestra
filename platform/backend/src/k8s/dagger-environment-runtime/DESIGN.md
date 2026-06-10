# Per-Environment Dagger Sandbox — Design & PoC

**Goal (from product):** An Agent picks an **Environment**; its Dagger code-sandbox
runtime becomes **physically isolated per environment** (separate engine pod per
env, in the env's namespace) and gets **that Environment's network access** —
reusing the *exact* machinery that already governs MCP server pods. No new
network model: reuse Environments + their UI-configured `networkPolicy` + the
existing CNI-aware policy builders.

## Decision

Layered, per-environment:

1. **Per-environment Dagger engine pod**, lazily provisioned by the backend
   (mirroring `mcp-server-runtime` pod orchestration), in the Environment's
   namespace, labelled `app=dagger-engine` + `dagger-environment-id=<id>`.
2. **The Environment's egress policy applied to that engine pod** via the
   existing `mcp-server-runtime/network-policy.ts` builders + `getK8sCapabilities()`
   selection + the create-or-replace apply pattern. Same policy an MCP server in
   that environment gets — picks plain `NetworkPolicy` / `CiliumNetworkPolicy` /
   GKE `FQDNNetworkPolicy` / AWS `ApplicationNetworkPolicy` per cluster capability.
3. **The in-pod iptables egress-firewall sidecar is kept** as the guaranteed
   L3/L4 floor (block internal/metadata) — it works even on CNIs that don't
   enforce NetworkPolicy. The Environment policy layers *on top* (intersection).
4. **Routing:** an Agent carries `environmentId`; at `run_command` time the
   backend resolves the env → its engine's `kube-pod://` runner host → runs there.

### The make-or-break question (resolved)

> Does a CNI NetworkPolicy on the **engine pod** actually constrain the
> **buildkit exec** containers' egress? (Execs run in a buildkit child netns.)

**Answer: yes** — because exec traffic is **SNAT'd to the engine pod's IP** before
it leaves the pod. Evidence (directly observed while building the egress-firewall
sidecar):

- Execs run in a child netns on a bridge (`10.87.0.0/24`) inside the engine pod;
  their traffic is *forwarded* through the pod's root netns and **SNAT'd to the
  engine pod IP** on the way out `eth0` (return traffic worked only via conntrack,
  and the pod-IP/metadata targets saw the engine pod as source).
- The exec's **DNS queries also egress the pod** (a port-53 carve-out in the
  pod's FORWARD chain was required for resolution to work).

A CNI enforces egress at the **pod's veth / endpoint identity**. Post-SNAT, the
exec traffic *is* the engine pod's egress (source = pod IP), and the exec's DNS
is visible at the pod boundary. Therefore a per-pod egress `NetworkPolicy`
governs it, and an FQDN policy can snoop the exec's (SNAT'd) DNS to learn allowed
IPs. **Caveat:** validate on the target enforcing CNI (Cilium / Dataplane V2 /
Calico) before relying on it in prod — especially FQDN, where buildkit's DNS
handling is the one variable. The iptables floor is why this is safe to ship
incrementally: even if a given CNI's FQDN snooping misses buildkit DNS, the
internal/metadata block still holds.

(The plan-challenger raised this as a possible blocker — "NetworkPolicy governs
the pod's OWN OUTPUT, not forwarded child-netns traffic." That inference is
unsupported here: the sidecar exists because the prod chart renders *no* engine
policy and because enforcement is CNI-dependent, **not** because a policy can't
see exec traffic. Post-SNAT the exec traffic carries the pod identity, so it can.)

## Reuse map (what we call, unchanged)

| Need | Reused symbol | File |
| --- | --- | --- |
| Resolve env → effective policy | `resolveEffectiveNetworkPolicy()` | `services/environments/network-policy.ts` |
| Build the right policy object | `buildManagedNetworkPolicy` / `buildManagedCiliumNetworkPolicy` / `buildManagedGkeFqdnNetworkPolicy` / `buildManagedAwsApplicationNetworkPolicy` | `k8s/mcp-server-runtime/network-policy.ts` |
| Pick provider by cluster | `getK8sCapabilities()` + `shouldUse*NetworkPolicy()` / `shouldManageK8sNetworkPolicy()` | `k8s/capabilities.ts`, `…/network-policy.ts` |
| Policy name | `constructManagedNetworkPolicyName()` | `…/network-policy.ts` |
| k8s clients / kubeconfig / namespace | `createK8sClients`, `loadKubeConfig` | `k8s/shared.ts` |
| Env model + `networkPolicy` jsonb | `EnvironmentModel`, `NetworkPolicy` (`egressMode`/`domainPreset`/`allowedDomains`/`allowedCidrs`) | `models/environment.ts`, `types/environment.ts` |
| RBAC for pods/deployments/networkpolicies/CRDs | `mcpManagerRules` | `helm/archestra/templates/_helpers.tpl` — **already covers the dagger engine pod; no RBAC change needed** |

The builders target whatever `podSelectorLabels` we pass, so we pass the dagger
engine pod's labels and get an identical-shape policy.

## What's in the PoC (this branch)

1. **Agent → Environment binding** — additive nullable `environment_id` FK on
   `agents` (+ migration). The seam the agent edit form's Environment selector
   writes to.
2. **`dagger-environment-runtime/network-policy.ts`** — a thin reuse wrapper:
   given an `EffectiveNetworkPolicy` + capabilities, produce the correct policy
   object for a dagger engine pod (delegates entirely to the MCP builders).
3. **Unit test** (`network-policy.test.ts`, vitest, no cluster) proving the
   thesis: an Environment's `networkPolicy` → the correct k8s policy object
   (restricted egress reflects `allowedCidrs`; FQDN provider selected when
   `allowedDomains` present and the cluster supports it; `egressMode:"off"` →
   deny-all; unrestricted → unmanaged). This is the locally-verifiable proof that
   the reuse is real and correct.

## Deferred (specced, not in PoC) — and why

- **Engine pod provisioning lifecycle** (`provisionEngineForEnvironment`): mirror
  `K8sDeployment.startOrCreateDeployment` + `applyK8sNetworkPolicy`, lazily on
  first use, `emptyDir` cache for PoC → **StatefulSet + per-env PVC** for prod
  (Codex: PVC ownership/cache; expect 30–90s cold start; wait for Ready + probe a
  minimal Dagger query before handing out the runner host). **Optimization
  (plan-challenger):** only provision a dedicated engine for environments whose
  effective policy is *restricted/off*; `unrestricted`/no-policy agents reuse the
  one shared warm engine — avoids duplicating a privileged engine + PVC per env.
- **Routing — the one piece that needs Rust** (`runSandbox` runner host):
  dagger-sdk 0.21 binds the engine at **session connect** via the process-global
  `_EXPERIMENTAL_DAGGER_RUNNER_HOST`; there is **no per-call runner-host API**
  (Codex-confirmed; `Config::builder()` in `sandbox-core/.../dagger.rs` has no
  runner-host option). So per-environment routing requires:
  - add optional `runnerHost?: string` to `RunSandboxInput` (napi);
  - in Rust, replace the singleton session with a **session pool keyed by runner
    host** (`Map<RunnerHost, SessionHandle>`), each session started with that
    host in its startup env, preserving warm-base reuse per engine;
  - thread `environmentId → runnerHost` from the MCP `run_command` context
    (`ArchestraContext` gains `environmentId`) down through
    `skill-sandbox-runtime-service` → `sandbox-runtime-service.runCommand`.
  **Not built here:** cargo/Rust isn't installed in this environment and there's
  no prebuilt `.node`, so the napi can't be rebuilt or run locally. The change is
  small and well-scoped; it's the honest follow-up. (No no-Rust alternative
  exists: a TCP proxy can't infer the Environment from Dagger's GraphQL, and the
  SDK commits to its engine at connect — Codex.)
- **Frontend** Environment selector on the agent edit form (writes `environmentId`).

## How the PoC is verified locally

- **Unit test** (CI-safe): `pnpm vitest network-policy` in the new module — proves
  env policy → correct k8s object across egress modes + provider selection.
- **Migration**: `pnpm db:generate` produces the additive `environment_id` column;
  `drizzle-kit check` passes.
- **Live policy-object application** (manual, against the dev k3s): apply a sample
  per-env engine + its policy and `kubectl get networkpolicy -o yaml` to confirm
  the rendered object matches the Environment's UI config. (Enforcement itself is
  the CNI's job; the dev k3s runs flannel which doesn't enforce — enforcement is
  validated by the SNAT analysis above + a Cilium/Calico cluster in prod.)
- **Engine egress behaviour** (the floor): already proven for the iptables sidecar
  (metadata + RFC1918 blocked, public/DNS/npm/pip allowed), driven via the Dagger
  CLI since the napi addon isn't buildable here.
