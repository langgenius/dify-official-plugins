# Kling AI Tool Plugin for Dify

Official Kling AI plugin for Dify workflows and agents supporting **Text-to-Video**, **Image-to-Video** (with start/end keyframes), and **Image Generation & Editing** across both **Global (`kling.ai`)** and **Mainland China (`klingai.com`)** accounts.

## Configuration

1. Obtain an API key from [Kling AI Global Console](https://kling.ai/dev/api-key) or [Kling AI China Console](https://klingai.com/dev/api-key).
2. In **Dify Console → Tools → Kling AI → Authorize**, choose your region (`Global (.ai)` or `China (.com)`) and enter your Kling API Key.

For remote MCP integration in Claude, Cursor, VS Code, or Antigravity, see the Kling AI Plugin MCP endpoints:
- Global: `https://kling.ai/mcp/plugin` ([Guide](https://kling.ai/app/mcp/guide))
- China: `https://klingai.com/mcp/plugin`
