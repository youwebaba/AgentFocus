# AgentFocus field tests

## Computer Access

| Check | Observed result |
| --- | --- |
| Native and canvas fixtures | With test-only approval, one MCP connection attached both fixtures and captured four Windows Graphics Capture (WGC) frames. Separate readbacks confirmed the two text values, the applied native label, and the canvas marker. The two typing calls overlapped by 28.6 ms. The run verified individual detach followed by grant release. |
| Dear ImGui and Nuklear with test approval | One connection controlled both unmodified stock Direct3D 11 demos in the background. Sixteen WGC frames verified the ImGui counter changing from 0 to 1, the Nuklear checkbox, both editor carets, distinct `Button` and `Widgets` input, and persistent inner-panel drags of 250 pixels down and 175 pixels right. The monitor observed pointer motion and four unrelated foreground PID transitions, with zero target activations or violations in 1,744 stacking checks. Both attachments detached and the grant ended. |
| Dear ImGui and Nuklear with human approval | The user chose **Allow once** in the production panel. The 32.503-second run repeated the same action checks with 16 WGC frames. The monitor observed pointer motion and 22 unrelated foreground PID transitions, including switches during typing. Neither demo activated, and 2,032 stacking checks found zero violations. Both attachments detached and the grant ended. |
| Remembered permission with human approval | A human chose **Always allow** and **Save and allow** for a named client using an isolated, hash-matched copy of the checkout with zero attached targets. The saved grant survived detach. A fresh connection reused it in 440 ms with a new connection grant ID. Revocation ended the active grant and removed its saved file. The regular permission profile was unaffected. |
| Regression and panel rendering | After the saved-permission filename fix, the WGC-enabled suite passed all 102 tests in 36.238 seconds with no skips. The isolated grant component test also passed. The inert preview captured 13 WGC frames, including five Computer Access panel states. |

The dual-demo run with test approval measured overlap across whole child dispatch calls, including their safety checks. Typing overlapped by 1.53 seconds and dragging by 1.48 seconds. The first run missed the ImGui caret in a paired capture. Both passing runs took an immediate WGC readback after each editor focus click before sending the paired typing request. Compatibility with other apps or gameplay remains unverified.

Follow the [Windows setup instructions](README.md#install-on-windows) before running the checks from the checkout. `--run` uses test-only approval restricted to freshly launched targets. For either `--attended` command, choose **Allow once** in the production panel, keep the targets in the background, and switch among unrelated apps while moving the pointer.

```powershell
& .\.venv\Scripts\python.exe -E -B -m tests.computer_trial --run
& .\.venv\Scripts\python.exe -E -B -m tests.computer_trial --attended
.\tests\build_imgui.ps1
.\tests\build_nuklear.ps1
& .\.venv\Scripts\python.exe -E -B -m tests.dual_trial --run
& .\.venv\Scripts\python.exe -E -B -m tests.dual_trial --attended
& .\tests\computer_grant.ps1
& .\tests\native_preview.ps1 -ConfirmInertPreview
```

To repeat the isolated remembered-permission check, run `& .\tests\remember_trial.ps1` and approve **Always allow** followed by **Save and allow** for the named test client displayed in the panel. The harness checks reactivation and revokes its saved grant automatically.

## Earlier fixture and Blender trials

An earlier Computer Access checkpoint passed 35 broker, visual-scope, and protocol tests and seven separate MCP protocol cases. The results below describe earlier standalone runs.

| Check | Observed result |
| --- | --- |
| Native and canvas regression suite | A Windows Graphics Capture (WGC) run from the 0.3.1 source checkout passed all 33 tests in 30.671 seconds with no skips. It covered refused stale and replayed frames, supported native actions, cooperative canvas readback, covered-window capture, and Blender adapter checks. The monitor crossing was between displays at 96 DPI. |
| Foreground switching and window stacking | The fixture harness completed 50 operations and captured five WGC frames in 16.96 seconds. Native label, canvas click, and canvas text readbacks passed. Both attachments stayed active. The harness observed cursor movement and 67 unrelated foreground PID transitions during operations. Across 1,068 stacking observations, 914 foreground pairs were stable enough to compare and no stacking violation was observed. Neither target was observed in the foreground. |
| Consent | An earlier 0.3.1 build passed an attended fixture run with human approval, native readback, unrelated foreground switches, and revocation through the panel. The updated panel passed the live close-only check with a denial and a revoked guard, along with the pending-state rendering check. |
| Blender 5.3.1 house | Offline background Blender wrote the scene and a 960 × 960 render. A separate background process reopened the scene and verified exactly two meshes. The cube had eight vertices and six quad faces. The pyramid had five vertices, four triangular faces, and a quad base. Both artifact hashes matched before and after reopening. The observer sampled foreground state 1,065 times and observed three unrelated foreground transitions and cursor movement. No visible Blender window or Blender foreground activation was observed. |

Foreground and cursor telemetry is sampled. The counts cannot identify who moved the cursor or how many user gestures or distinct apps caused the transitions. The stacking check used disposable native and canvas fixtures with test-only approval. Earlier approval for the updated native fixture remains unverified. The visual-control scope received real approval in the attended Nuklear and ImGui trials below. Active-panel rendering, manual taskbar reopening, dragging the panel, and mixed-DPI crossing remain unverified for the updated native fixture. The Blender run exercised its background data API and verifies only the included demo workflow.

## Experimental visual control: stock Direct3D 11 samples

These checks concern the separate `visual_control` window-message path. They used disposable builds compiled from unmodified upstream sources. The build scripts pin downloaded source archives by SHA-256. Unattended trials used automated test consent. The attended Nuklear and ImGui trials received human approval through the real permission panel under the earlier single-window flow. Their per-window approval does not demonstrate Computer Access behavior. The path uses WGC screenshots for visual readback and checks accessible UIA state as a safety baseline. It sends window-local messages and does not use global input or app-specific APIs. Foreground and cursor observations are sampled.

| Check | Observed result |
| --- | --- |
| Windows and capture setup | Windows at 96 DPI with WGC enabled. The full WGC regression suite passed 84/84 tests in 31.586 seconds with no skips. |
| Dear ImGui baseline | The stock Win32 Direct3D 11 sample from [Dear ImGui v1.91.9b](https://github.com/ocornut/imgui/tree/v1.91.9b/examples/example_win32_directx11) had zero child HWNDs and no client widgets reported by UIA. The only native buttons were Windows caption buttons. Exact-coordinate native click, drag, and type were refused. |
| Dear ImGui synchronous baseline | On unmodified stock Dear ImGui v1.91.9b Win32/DX11, synchronous `SendMessageTimeoutW` calls failed the counter check. A diagnostic copy showed `WM_MOUSELEAVE` clearing the stored mouse position before the separately sent press. Plain queued click delivery worked. The backend's handling is visible in [`imgui_impl_win32.cpp`](https://github.com/ocornut/imgui/blob/v1.91.9b/backends/imgui_impl_win32.cpp#L630-L666). The leave notification uses Microsoft's [`TrackMouseEvent`](https://learn.microsoft.com/en-us/windows/win32/api/winuser/ns-winuser-trackmouseevent) behavior. |
| Dear ImGui automated trials | Two automated trials against the unmodified stock sample succeeded. With `pointer_delivery="imgui_win32"`, the counter changed from 0 to 1, and Basic input showed a focused caret and `Hello, world!Button`. A held title-bar drag with plain queued dispatch did not move the window. The ImGui profile appends opposing +1 and −1 wheel deltas at the physical endpoint before button-up. Each is 1/120 of a detent. Other apps may scroll or react to them. With the profile, the internal panel and its controls moved down 250 pixels together. |
| Dear ImGui attended live trial | A user approved the production MCP request in the real permission panel. The 17.01-second trial completed six operations. Sampled pointer movement was observed during all six. The monitor recorded 35 unrelated foreground PID transitions and 511 stable stacking checks with zero violations. It observed no ImGui activation. The counter changed from 0 to 1, the focused caret and `Hello, world!Button` were verified, and the internal panel and its controls moved down 250 pixels together. The trial detached successfully. Observations are sampled and apply to this test and geometry only. |
| Nuklear unattended trial | The unmodified stock [Nuklear v4.13.3 Direct3D 11 demo](https://github.com/Immediate-Mode-UI/Nuklear/tree/v4.13.3/demo/d3d11) captured at 802 × 632 with zero child windows and no UIA client buttons, edits, or sliders. The run checked a box, dragged a slider, expanded Widgets and Input, clicked the Default field, and typed `Widgets`. The glyph match with the rendered label was checked separately. It also dragged the internal Overview panel 175 pixels right by its header and confirmed its controls moved. The run completed 607 stable stacking checks in 18.94 seconds with no target activation, mouse movement, or unrelated app switching, then detached. It used automated test consent without displaying the approval UI. Results apply to this fixed 96 DPI screenshot geometry. |
| Nuklear attended live trial | A human approved the production MCP request in the real permission panel. During the 24.46-second control phase, the harness observed 42 unrelated foreground PID transitions and cursor movement, completed 740 stable stacking checks with zero violations, observed no target activation or target foreground, and detached successfully. Seven actions completed with zero native child windows and no UIA client widgets. At 802 × 632, WGC readback confirmed the checked box, slider, expanded UI, visible caret, and exact `Widgets` text by comparison with the visible label glyphs. It also confirmed the internal panel and its controls after a 175-pixel rightward header drag. The run did not capture user keystrokes. These observations cover this test and geometry only. |

To reproduce the ImGui baseline and interactive trial from the checkout, first build the pinned source archive, then run the disposable sample check. The script compiles the unmodified upstream example. Use the attended option only with separate human approval for that exact sample and purpose.

```powershell
.\tests\build_imgui.ps1
& .\.venv\Scripts\python.exe -E -B -m tests.imgui_trial --baseline
& .\.venv\Scripts\python.exe -E -B -m tests.imgui_trial --run
& .\.venv\Scripts\python.exe -E -B -m tests.imgui_trial --attended
```

The separate `--title-drag` diagnostic checks the standard queued delivery and is expected to fail on the stock sample. It is optional and is not required to check the `imgui_win32` profile.

Build and run the Nuklear sample with the disposable test trial.

```powershell
.\tests\build_nuklear.ps1
& .\.venv\Scripts\python.exe -E -B -m tests.nuklear_trial --confirm-disposable-trial
```

For the attended Nuklear trial, opt in explicitly and switch among unrelated apps while it runs. The harness requests consent for the sample and waits for the user-approved interaction.

```powershell
& .\.venv\Scripts\python.exe -E -B -m tests.nuklear_trial --confirm-disposable-trial --attended
```

## Repeat the checks

Build AgentFocus and install its Python dependency using the [setup instructions](README.md#install-on-windows). Run these commands from the checkout. The WGC checks require an interactive Windows desktop with capture available.

```powershell
$env:AGENTFOCUS_TEST_WGC = '1'
& .\.venv\Scripts\python.exe -E -B -m unittest discover -s tests -t . -v
& .\.venv\Scripts\python.exe -E -B tests/test_consent.py --capture-live
```

To check unrelated app switching and stacking, move the pointer and switch among unrelated foreground apps while this runs. The summary reports whether the required switching was observed during tool calls.

```powershell
& .\.venv\Scripts\python.exe -E -B -m tests.active_use --check-stacking
```

To exercise approval and revocation through the real panel against a disposable fixture, run the attended check. Approve the fixture, switch between unrelated apps during the test, then use **Take over and revoke** as directed by the harness.

```powershell
& .\.venv\Scripts\python.exe -E -B tests/attended.py --confirm-attended --require-unrelated-switch
```

With Blender installed, repeat the [house demo](README.md#render-a-two-mesh-house-in-blender) and inspect `run.json` beside its two generated artifacts.
