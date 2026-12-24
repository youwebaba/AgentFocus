# AgentFocus

AgentFocus is a local Windows MCP server that lets an agent inspect, capture, and operate a supported background window while you work in other apps. You approve one window and a permission scope. Bringing the attached app to the foreground ends the attachment.

![AgentFocus permission panel illustrated with a sample application](docs/images/permission.png)

AgentFocus supports inspection of accessible controls, window-targeted capture, and actions on supported native edit controls and buttons. A cooperative canvas fixture demonstrates app-specific click, double-click, drag, scroll, and text actions. Compatibility depends on the application and its controls. Windows shares the desktop pointer, so custom-rendered apps need a cooperative adapter for background input.

## Give this to your agent

The [agent setup and operating instructions](https://github.com/youwebaba/AgentFocus/blob/main/AGENTS.md) cover installation, verification, and window permissions. Copy this prompt into your agent's session.

```text
Read https://github.com/youwebaba/AgentFocus/blob/main/AGENTS.md and follow the linked Windows setup to install AgentFocus and verify that its MCP status tool responds. Check for an existing registration and keep it intact. Limit changes to the checkout and the new registration, if needed. Leave all window permission decisions to me.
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

For your own tasks, give the agent an executable basename or PID, the action you want, and the outcome to verify. Use the smallest scope that fits. `inspect` reads accessible controls, `capture` adds window screenshots, and `control` adds supported actions. Read the permission panel before approving. Pending requests expire after one minute and attachments expire after five minutes.

Each mutation consumes the frame returned by a recent `inspect` or `screenshot`. Frames expire after 30 seconds. Observe again before each action and check the resulting app state. To revoke access, use **Take over and revoke**, bring the attached app to the foreground, or have the agent call `detach`. See the [agent operating instructions](AGENTS.md) for the complete handoff.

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

AgentFocus is available under the [MIT License](LICENSE).
