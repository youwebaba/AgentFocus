# AgentFocus field tests

| Check | Observed result |
| --- | --- |
| Native and canvas regression suite | A Windows Graphics Capture (WGC) run from the 0.3.1 source checkout passed all 33 tests in 30.671 seconds with no skips. It covered refused stale and replayed frames, supported native actions, cooperative canvas readback, covered-window capture, and Blender adapter checks. The monitor crossing was between displays at 96 DPI. |
| Foreground switching and window stacking | The fixture harness completed 50 operations and captured five WGC frames in 16.96 seconds. Native label, canvas click, and canvas text readbacks passed. Both attachments stayed active. The harness observed cursor movement and 67 unrelated foreground PID transitions during operations. Across 1,068 stacking observations, 914 foreground pairs were stable enough to compare and no stacking violation was observed. Neither target was observed in the foreground. |
| Consent | An earlier 0.3.1 build passed an attended fixture run with human approval, native readback, unrelated foreground switches, and revocation through the panel. The updated panel passed the live close-only check with a denial and a revoked guard, along with the pending-state rendering check. |
| Blender 5.3.1 house | Offline background Blender wrote the scene and a 960 × 960 render. A separate background process reopened the scene and verified exactly two meshes. The cube had eight vertices and six quad faces. The pyramid had five vertices, four triangular faces, and a quad base. Both artifact hashes matched before and after reopening. The observer sampled foreground state 1,065 times and observed three unrelated foreground transitions and cursor movement. No visible Blender window or Blender foreground activation was observed. |

Foreground and cursor telemetry is sampled. The counts cannot identify who moved the cursor or how many user gestures or distinct apps caused the transitions. The stacking check used disposable native and canvas fixtures with test-only approval. The earlier attended approval run preceded the updated panel and stacking behavior. Attended approval, active-panel rendering, manual taskbar reopening, dragging the panel, and mixed-DPI crossing remain unverified on the updated desktop build. The Blender run exercised its background data API and verifies only the included demo workflow.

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
