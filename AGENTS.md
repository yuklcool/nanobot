Keep execution and policy in the Python gateway. For a fix, reproduce the user-visible failure in the closest existing test; change the owner rather than adding a fallback to a client. Support same-version hosts; do not add legacy fallbacks solely to support version skew.

In the WebUI, present transient, blocking, disconnection, or recoverable errors and action notices through the shared Toast primitives (`useToast`, `useToastAttempt`, `PersistentToast`) in `webui/src/components/ui/toast.tsx` rather than custom inline banners or floating bars; keep single-field form validation inline next to the input.

If the owning code or tests are unclear, use the [navigation index](.agent/navigation.md).

Avoid unrelated formatting churn. Do not run `ruff format`.

当用户说“按照最新的合并流程执行”（或要求同步/合并上游）时，先通过 GitHub 读取远端 `yuklcool/nanobot` `develop` 分支最新的 [docs/upstream-merge.md](docs/upstream-merge.md)（避免本地副本落后），再严格按其中步骤与用户指定范围执行；不部署、不发布、不改动用户本地工作区、不在本地运行测试。
