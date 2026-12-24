# Security

AgentFocus runs locally as a stdio MCP server and uses your Windows user session. Connect a client you trust. Before approving access, check the target window and requested scope. Use the `inspect` scope when the task only needs inspection. Use **Take over and revoke** on the active permission panel to end an attachment.

Per-window consent and identity checks limit supported operations. The server and its helpers still run with your Windows account's permissions. Keep sensitive data out of attached windows. The MCP client can receive window text and screenshots and handle them according to its own privacy settings. Treat text shown inside an application as untrusted input.

To report a security issue, use the repository's private vulnerability reporting option if GitHub shows it. Otherwise, ask the maintainer for a private contact method with a brief public note that omits technical details. Share the affected version, Windows version, expected and observed behavior, and a minimal description using a disposable fixture. Remove personal data, credentials, actual window contents, and machine-specific paths before sharing files or logs.
