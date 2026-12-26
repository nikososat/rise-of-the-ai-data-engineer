# Weather MCP server and agent

A Databricks agent that answers questions such as "Should I bring a jacket to Austin, TX on Tuesday?". It gets every fact from an MCP server that runs as its own Databricks App.

The agent runs in the Databricks Playground. The assignment asks for an Agent Bricks agent, but my Free Edition workspace does not offer Supervisor Agent, the Agent Bricks type that accepts custom MCP servers. See [Build the agent](#3-build-the-agent).

```mermaid
flowchart LR
    U[User] --> A[Agent in Databricks Playground<br/>GPT OSS 120B + agent/system_prompt.md]
    A -- MCP, streamable HTTP --> S[Databricks App mcp-weather<br/>weather_mcp_server.py]
    S --> P[predictions.py<br/>decision rules]
    S --> B[weather_broker.py<br/>HTTP and parsing]
    B --> O[Open-Meteo]
    B --> N[US National Weather Service]
```

## Links

- App URL: https://mcp-weather-7474644976239612.aws.databricksapps.com/ (needs a Databricks sign-in with access to the app; the MCP endpoint is `/mcp`)
- Source code: https://github.com/nikososat/rise-of-the-ai-data-engineer/tree/main/weather-mcp-agent
- Agent evidence: see [Demonstration](#demonstration)

## Tools

| Tool | What it does |
| --- | --- |
| `get_current_weather` | Temperature, conditions, humidity and wind right now |
| `get_forecast` | Daily highs, lows, precipitation chance and conditions, up to 16 days |
| `predict_umbrella_needed` | Umbrella decision per day, with the reason and a confidence |
| `get_travel_recommendation` | Rates each day good, fair or poor, and says what to wear and pack |
| `compare_locations` (stretch) | Ranks 2 to 5 places |
| `get_weather_alerts` (stretch) | Active severe-weather alerts, US only |
| `get_historical_weather` (stretch) | Recorded weather for past dates |

## The prediction logic

`predictions.py` holds the rules, and the tool docstrings explain them to the agent.

- **Umbrella:** needed when the precipitation chance is at least 40%, or when at least 1 mm is expected with a chance of at least 20%. Snow calls for a hat and boots instead. Gusts above 50 km/h call for a hooded raincoat, because an umbrella would blow out.
- **Clothing:** a warm coat when the feels-like high is 8 °C or below, otherwise a jacket when the feels-like low is 15 °C or below.
- **Travel rating:** storms, freezing rain, heavy rain or snow, damaging gusts and extreme temperatures make a day poor. Milder versions make it fair.
- **Confidence:** high up to 3 days ahead, medium up to 7, low after that.

## Weather APIs and authentication

[Open-Meteo](https://open-meteo.com/en/docs) covers the whole world and needs no key for non-commercial use. The [National Weather Service API](https://www.weather.gov/documentation/services-web-api) adds official US alerts, and is the backup forecast for US places. It needs no key either. Because neither needs a credential, there is no secret to store and none in this repository.

Callers reach the MCP server through Databricks Apps, which requires a Databricks OAuth token and the CAN USE permission on the app.

## Errors

Tools never return a stack trace. A failure comes back as data that the agent can act on:

```json
{"ok": false, "error": "location_not_found",
 "message": "Could not find a place called 'Austin, FR'.",
 "suggestion": "Ask the user to clarify the location. Did they mean: Austin, Texas, United States?"}
```

Timeouts, rate limits and server errors are retried twice with a backoff. If Open-Meteo still fails, US locations fall back to the National Weather Service, and the `source` field says so. Locations are cached for a day and forecasts for 10 minutes.

## Setup

### 1. Check that Databricks can reach the APIs

Databricks Free Edition allows outbound traffic only to a limited set of domains, so run this in a notebook first. Each line should print 200. A 429 means that the shared address is rate limited at the moment, so try again later.

```python
import requests
for url in ["https://geocoding-api.open-meteo.com/v1/search?name=Athens",
            "https://api.open-meteo.com/v1/forecast?latitude=38&longitude=23.7&current=temperature_2m",
            "https://archive-api.open-meteo.com/v1/archive?latitude=38&longitude=23.7&start_date=2026-01-01&end_date=2026-01-01&daily=temperature_2m_max",
            "https://api.weather.gov/alerts/active?area=IL"]:
    try:
        print(requests.get(url, timeout=10).status_code, url)
    except requests.RequestException as error:
        print("BLOCKED", url, type(error).__name__)
```

### 2. Deploy the MCP server

With the [Databricks CLI](https://docs.databricks.com/aws/en/dev-tools/cli/), from the root of this repository:

```bash
databricks apps create mcp-weather
databricks sync ./mcp_server /Workspace/Users/<your-email>/mcp-weather
databricks apps deploy mcp-weather --source-code-path /Workspace/Users/<your-email>/mcp-weather
```

Without the CLI, upload the files in `mcp_server/` to a workspace folder, create a custom app called `mcp-weather` under **Compute > Apps**, and deploy it from that folder.

Keep the `mcp-` prefix, because Databricks uses it to recognise MCP servers. Opening the app URL should show `{"status": "running", "mcp_endpoint": "/mcp"}`.

### 3. Build the agent

This is the setup that produced the [demonstration](#demonstration).

1. Open **Playground** and choose the model **GPT OSS 120B**.
2. Open **Tools > MCP Servers > Custom MCP Server** and select `mcp-weather`.
3. Paste [system_prompt.md](agent/system_prompt.md) in as the system prompt, then ask a question.

Anyone else who uses the server needs CAN USE on the `mcp-weather` app.

**Why not Agent Bricks:** the plan was a Supervisor Agent, which Databricks now labels as legacy. The **Create Agent** dialog in my Free Edition workspace offers only Information Extraction, Document Parsing, Text Classification, Genie Agent and code-your-own, so I ran the same tools and system prompt in the Playground. The Playground cannot currently export an agent that uses MCP servers, so the agent has no endpoint of its own. The MCP server is deployed.

### Run it locally

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r mcp_server/requirements.txt pytest
python -m pytest                             # offline, uses canned API responses
python mcp_server/weather_mcp_server.py      # serves http://localhost:8000/mcp
```

## Demonstration

Four questions asked in the Playground on 27 December 2026 (Athens time). Each screenshot shows the tool call, its output, or the final answer.

| # | Question | Tool called | Answer |
| --- | --- | --- | --- |
| 1 | Will it rain in Chicago tomorrow? | `predict_umbrella_needed` | Rain is unlikely: 32% chance, 0.1 mm expected. No umbrella needed. |
| 2 | Should I bring a jacket to Austin, TX on Tuesday? | `get_travel_recommendation` | Yes. Overcast, with a high of 64 °F and a low of 49 °F. |
| 3 | Which is best for a walk on Tuesday: Miami, Austin, TX or San Diego? | `compare_locations` | Austin, with no chance of rain. Miami has 2% and San Diego 55%. |
| 4 | What's the weather in Qwzxville? | `get_current_weather`, which returned `location_not_found` | It cannot find the place and asks for the spelling or a nearby city. It does not invent any weather. |

### 1. Will it rain in Chicago tomorrow?

![Tool call, output and answer for the Chicago question](evidence/01_chicago_rain.png)

### 2. Should I bring a jacket to Austin, TX on Tuesday?

![Tool call for the Austin question](evidence/02a_austin_jacket.png)

![Tool output and answer for the Austin question](evidence/02b_austin_jacket.png)

### 3. Which is best for a walk on Tuesday: Miami, Austin, TX or San Diego?

![Tool call for the comparison question](evidence/03a_compare.png)

![Rest of the output and the answer for the comparison question](evidence/03b_compare.png)

### 4. What's the weather in Qwzxville?

![Tool call, error output and answer for an unknown place](evidence/04_bad_location.png)

## Limitations

- The agent runs in the Playground and is not deployed as an endpoint.
- Open-Meteo's free tier is for non-commercial use and limits calls per IP address. A cloud app shares its outgoing address with others, so the limit can be reached by someone else's traffic. US places then use the backup. Other places return `rate_limited`.
- The backup covers about 6 days and has no precipitation amounts, feels-like values or gusts.
- Alerts cover the US only.
- The rules use daily totals, so they cannot say whether rain falls in the morning or the evening.
- The thresholds are reasonable defaults that I chose, not values fitted to data.
- On Free Edition an app stops 24 hours after it starts, and has to be started again.
