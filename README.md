# AgentFocus

AgentFocus is a local Windows MCP server that lets an agent inspect, capture, and operate supported background windows while you work in other apps. You can approve one window and scope, or grant Computer Access for up to four distinct app processes on one connection. Bringing an attached app to the foreground ends its attachment.

Start with the [setup prompt for your agent](#give-this-to-your-agent). Once connected, [try a disposable window](#try-it-with-a-disposable-window) or [give your agent two background tasks](#use-computer-access-with-two-apps).

![AgentFocus permission panel illustrated with a sample application](docs/images/permission.png)

AgentFocus supports inspection of accessible controls, window-targeted capture, and actions on supported native edit controls and buttons. A cooperative canvas fixture demonstrates app-specific click, double-click, drag, scroll, and text actions. The experimental `visual_control` scope sends ordinary Win32 window messages to one approved custom-rendered surface, using locations from fresh Windows Graphics Capture (WGC) screenshots. It can be refused by its guards. Message delivery does not guarantee app behavior or background state. See [FIELD-TESTS.md](FIELD-TESTS.md) for current results.

Pointer delivery is synchronous by default. The explicit `attach(..., scope="visual_control", pointer_delivery="queued")` option queues click and drag messages. The separate `pointer_delivery="imgui_win32"` profile queues clicks and uses synchronous `WM_CHAR` typing. Its drags add two window-local wheel messages at the endpoint to support the tested stock ImGui Win32 backend. That wheel workaround can trigger scrolling or other app behavior. Queued messages already accepted by Windows can outlast revocation. After each dispatch, verify the result with a fresh WGC screenshot while still authorized. Stop on revocation, target activation, or when the physical pointer enters the target's exposed client area. Never automatically retry an uncertain action. AgentFocus does not use the global mouse or switch to another input path.

Use `visual_control` only with a non-protected test app and no secrets. It supports click, drag, and short text entry on an enabled, visible top-level window with no visible child windows and compatible DPI geometry. Text is limited to 1–128 printable ASCII characters. After clicking, the next WGC frame must be the immediate next observation, within 30 seconds. Confirm visually that the intended editor is focused before typing. A later screenshot is required to verify results. Custom-rendered password fields are not detected. See the [agent operating instructions](AGENTS.md) for the guarded workflow.

## Give this to your agent

The [agent setup and operating instructions](https://github.com/youwebaba/AgentFocus/blob/main/AGENTS.md) cover installation, verification, and window permissions. Copy this prompt into your agent's session.

```text
Read https://github.com/youwebaba/AgentFocus/blob/main/AGENTS.md and follow the Windows setup to install AgentFocus and run its MCP protocol check. Reuse a matching registration or create one under an unused name. Keep existing registrations intact. Limit changes to the checkout and the new registration, if needed. I’ll open a fresh session after registration to verify that the status tool responds. Leave all window permission decisions to me.
```

## Install on Windows

Use a 64-bit Windows 10 or 11 PC with an interactive desktop. Install Git, Python 3.14 with the Windows `py` launcher, .NET Framework 4.8, and Visual Studio Build Tools with **Desktop development with C++**. Include the x64 MSVC toolchain and a Windows 10 or 11 SDK for the native build. Install the Codex CLI if you plan to use Codex.

Run the following from the parent folder where you want the checkout. Each step should finish successfully before you continue.

```powershell
git clone https://github.com/youwebaba/AgentFocus.git
Set-Location -LiteralPath .\AgentFocus
py -3.14 -m venv .venv
& .\.venv\Scripts\python.exe -m pip install -r .\requirements.txt
.\build.ps1
```

The build creates the native executables in `bin/`. Keep that folder alongside the server. The commands use the virtual environment's Python directly.

## Connect an agent

In the environment where your Codex agent runs, check whether it already has an AgentFocus entry.

```powershell
codex mcp get agentfocus
```

Keep an existing entry if it is enabled and points to this checkout's absolute Python and script paths with the arguments shown below. If you intend to replace an entry that points elsewhere, run `codex mcp remove agentfocus` first. From the checkout, register the server when the entry is absent.

```powershell
$agentFocusPython = (Get-Item -LiteralPath '.\.venv\Scripts\python.exe' -ErrorAction Stop).FullName
$agentFocusServer = (Get-Item -LiteralPath '.\agentfocus.py' -ErrorAction Stop).FullName
codex mcp add agentfocus -- $agentFocusPython -E -B $agentFocusServer
codex mcp get agentfocus
```

Open a fresh Codex session and ask it to call AgentFocus `status`. Before approval, the server should report that it has no attachment. For another local MCP client, configure a stdio server using the same absolute Python executable and three arguments in order. The arguments are `-E`, `-B`, and the absolute path to `agentfocus.py`. Run the client in the same interactive Windows session as the target.

## Try it with a disposable window

Launch the bundled fixture from the checkout. Let the fixture stay in the background.

```powershell
Start-Process -FilePath (Resolve-Path -LiteralPath '.\bin\Fixture.exe').Path
```

Paste this into your agent's session.

> Use the AgentFocus MCP server to discover `Fixture.exe`. If exactly one fixture matches, request `control` scope for its exact HWND and PID and wait for me to approve in the Windows permission panel. Inspect the window, set **Fixture input** to **AgentFocus check** using the observed control ID, then inspect again for a fresh frame. Click **Apply fixture** using its observed window-relative bounds. Inspect once more to verify the label contains **Applied: AgentFocus check**, then detach. If approval is denied or a tool refuses an action or cannot verify the outcome, stop and report it.

In single-window mode, `attach` asks for approval for an exact window and scope. That attachment expires after five minutes. Computer Access covers the current connection and up to four distinct target PIDs without per-app prompts. Request the optional `visual_control` scope explicitly on each target that needs experimental window-message input.

Each mutation consumes the frame returned by a recent `inspect` or `screenshot` of that target. Frames expire after 30 seconds. `visual_control` mutations require a fresh WGC screenshot and check the captured pixels and accessible state again before dispatch. After a visual action, take another WGC screenshot and verify the result. A refusal means no mutation was dispatched. An unknown outcome means dispatch may have started, so do not retry automatically. In single-window mode, the panel button is **Take over and revoke**. See the [agent operating instructions](AGENTS.md) for the complete handoff.

## Use Computer Access with two apps

Open two supported apps in distinct processes and leave them in the background. Fill in the app names and tasks below, then paste the prompt into your connected agent.

```text
Read the AgentFocus parallel example at the URL below.
https://github.com/youwebaba/AgentFocus/blob/main/AGENTS.md#control-two-apps-in-parallel

Use AgentFocus Computer Access for [first task] in [first app] and
[second task] in [second app]. Use a dedicated MCP connection and call
status with {} first. If it already has an attachment or Computer Access
grant, leave it untouched and use a separate idle connection if available.
If you can't get an idle connection, stop and tell me.

Call computer_access on the idle connection for a fresh grant. Leave any
Windows approval and decision to save permission to me. Discover the two
exact windows and attach each with its observed PID and HWND, the new
access_id, and the minimum scope needed. Use the returned target_id for
each app and parallel for independent observations or actions across apps.

Use a fresh frame from the same target for each action and verify each
result with a follow-up observation. Stop on ambiguity, consent denial or
revocation, refusal, or an unknown outcome. Never retry an uncertain action.
On success or failure, call detach with {} on the dedicated connection if
you started a grant there. Report what you verified in each app.
```

Only you can grant or save permission in the Windows panel. Choose **Allow once** for the current connection. To remember access for an identified client, choose **Always allow**, then **Save and allow**. Generic launchers only offer **Allow once**. In a fresh connection, tell your agent to use Computer Access again. A matching saved permission lets `computer_access` issue a fresh grant without another approval prompt. It is tied to your Windows user, client identity, and relevant checkout file hashes.

`parallel` accepts two to four operations on different attached targets and returns their results in request order. Bringing a target process to the foreground releases that attachment and blocks its PID for the rest of the grant. You can review the grant with `status` or have the agent release one target with `detach` and its `target_id`.

Ending the grant with `detach` or disconnecting the client preserves saved permission. To end the grant and clear all saved Computer Access permissions for this checkout and Windows user, click **Stop all and revoke** or manually close the active panel. While disconnected, run `.\bin\Consent.exe --forget-computer-access` from the checkout to clear the saved permissions.

See the [Computer Access guide](AGENTS.md#computer-access), the [parallel example](AGENTS.md#control-two-apps-in-parallel), and the [concurrent fixture and app demos](FIELD-TESTS.md#computer-access).

## Render a two-mesh house in Blender

This standalone command uses Blender's own data API in a new offline background process. It creates a cube for the walls and a pyramid for the roof, renders the scene, and reopens the saved file in a separate background process to verify the geometry. The demo runs independently of MCP.

```powershell
& .\.venv\Scripts\python.exe -E -B .\af_blender.py --build-house
```

Install Blender before running the demo. If auto-discovery fails, append `--blender` and the quoted absolute path to your `blender.exe`. The command prints the output directory and writes `House.blend`, `House.png`, and `run.json` to a new `output/house-*` folder. Open `House.blend` to edit the scene or `House.png` to see the rendered result.

Open the [editable House.blend sample](examples/House.blend) to see the scene. Freshly generated scene files and renders may contain local paths in their metadata. Check them before sharing.

![Blender render of a cube with a pyramid roof](docs/images/house.png)

## Verify or remove

See the [field test report](FIELD-TESTS.md) for the measured outcomes, test commands, and coverage limits. The [architecture notes](ARCHITECTURE.md) describe the attachment lifecycle and compatibility boundaries.

To disconnect Codex, close sessions using the server, remove its entry, and check that the entry is absent.

```powershell
codex mcp remove agentfocus
codex mcp get agentfocus
```

Remove the corresponding stdio entry from any other clients. The source, virtual environment, native build, and generated output all live under the checkout. Save any outputs you want to keep before deleting that folder.

## Contribute

Open an issue to report a problem or propose a change. For a bug report or pull request, include the relevant Windows and app versions and the steps you used to reproduce or verify the behavior. Use the disposable fixtures or a sample project you can share.

## License

AgentFocus is **source-available and free for personal, non-commercial use** under the [AgentFocus Personal Use License](LICENSE).

Commercial use, including internal business use, paid client work, and integration into commercial products or services, requires a separate written license. Contact the maintainer via [Bill Wang's website](https://billwang.ai/) or [GitHub profile](https://github.com/youwebaba) for commercial licensing inquiries.

Previously released material retains any rights granted under its original MIT license; separately licensed third-party components retain their own terms.
