# Agent configuration

| Setting | Value |
| --- | --- |
| Where it runs | Databricks Playground |
| Model | GPT OSS 120B |
| Tool | **Tools > MCP Servers > Custom MCP Server**, Databricks App `mcp-weather` |
| MCP endpoint | `https://mcp-weather-7474644976239612.aws.databricksapps.com/mcp` |
| System prompt | The full text of [system_prompt.md](system_prompt.md) |

Supervisor Agent, the Agent Bricks type that accepts custom MCP servers, was not available in the Free Edition workspace.

## Tools

| Tool | Arguments |
| --- | --- |
| `get_current_weather` | `location` |
| `get_forecast` | `location`, `days` (1 to 16, default 7) |
| `predict_umbrella_needed` | `location`, `when` (default today) |
| `get_travel_recommendation` | `location`, `when` (default today) |
| `compare_locations` | `locations` (2 to 5), `when` (default today) |
| `get_weather_alerts` | `location` (US only) |
| `get_historical_weather` | `location`, `start_date`, `end_date` (optional) |
