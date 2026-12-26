# AI Support

A small internal support app: Streamlit on Databricks Apps, with all of its data in Lakebase (Postgres).

App: https://support-app-7474644976239612.aws.databricksapps.com

## Features

- View all tickets, with priority and message counts
- Filter tickets by status, and see how many are in each status
- Create tickets, add messages and update a ticket's status
- Delete a ticket after a confirmation step
- Input validation, and readable errors when the database is unavailable

## Files

| File | Purpose |
| --- | --- |
| `app.py` | User interface and SQL statements |
| `lakebase.py` | Lakebase connection and query helpers |
| `app.yaml` | Start command, and the names of the secret scope and key |
| `sql/01_schema.sql` | Tables, primary keys, foreign key and checks |
| `sql/02_sample_data.sql` | Sample tickets and messages for a new database |
| `sql/03_verify.sql` | Read-only queries that show the constraints and saved rows |

## Data model

`ticket_messages.ticket_id` is a foreign key to `tickets.ticket_id`, so a message cannot exist without its ticket. Deleting a ticket removes its messages in the same transaction.

## Setup

1. Run `sql/01_schema.sql`, then `sql/02_sample_data.sql`, in the Lakebase SQL editor.
2. Store the Lakebase connection URL as a Databricks secret (scope `database`, key `lakebase-url`) that the app can read.
3. Deploy this folder with Databricks Apps.

No credentials are stored in this code. The app reads the connection URL from Databricks Secrets when it runs.
