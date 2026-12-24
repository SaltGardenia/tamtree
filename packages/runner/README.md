# `packages/runner` (`tamtree_runner`)

The **Toolbox runtime**: what runs a Run tool step's vetted container image
(capability packs B1). Three parts, all in `tamtree_runner.toolbox`:

- **`agent`**: `tamtree toolbox-agent`, the one process given a container
  substrate. Workers call it over an internal network (`POST /v1/runs`) with a
  bearer token. It resolves the image by name among the images registered on
  its own side (`tamtree.toolbox_images`), builds the argv with the image's own
  `command`, caps the limits at the image's, and runs the step.
- **`docker`**: the Docker substrate. One internal network, one proxy container
  and one tool container per step, each under a fixed floor (read-only root,
  no capabilities, `no-new-privileges`, `nobody`, limits, no mounts), all
  removed when the step ends.
- **`kubernetes`**: the Kubernetes substrate, over the API server's REST API
  with the agent's in-cluster token (no client library). Per step: a proxy pod,
  a tool pod under the same floor (plus no service account token and DNS
  pointed at nothing; it reaches the proxy through a host alias), and two
  NetworkPolicies confining the tool to its proxy, all deleted when the step
  ends. The chart's `toolbox` values deploy the agent and the namespace.
- **`proxy`**: `tamtree toolbox-proxy`, the per-step egress proxy. It is the
  step network's only way out, allows only the step's verified Targets,
  refuses private and metadata addresses, and connects to the address it
  checked.
- **`client`**: `HttpToolboxAgent`, the worker's side.

Admission (which Targets a step may reach) is the engine's, in
`tamtree_engine.targets.toolbox`, before any request reaches the agent.

## Depends on / depended on by

Depends on `tamtree-kernel` (the `ToolboxRunRequest` wire type and the
registry) and `tamtree-plugin-sdk` (the `ToolboxImage` contract and the egress
checks), plus `httpx`, `starlette` and `uvicorn`. The server imports it only to
start the agent or the proxy and to build the worker's client; the engine
never imports it (import-linter Rule 4).
