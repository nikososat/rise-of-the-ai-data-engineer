import psycopg2
import streamlit as st

from lakebase import run_query, run_transaction, run_write_returning

STATUS_LABELS = {
    "open": "Open",
    "in_progress": "In Progress",
    "resolved": "Resolved",
}
PRIORITY_LABELS = {"low": "Low", "medium": "Medium", "high": "High"}

MAX_TITLE = 200
MAX_NAME = 100
MAX_MESSAGE = 5000


# --------------------------------------------------
# Database operations
# --------------------------------------------------

def load_tickets():
    return run_query(
        """
        SELECT
            t.ticket_id,
            t.title,
            t.status,
            t.priority,
            t.created_by,
            t.created_at,
            COUNT(m.message_id) AS message_count
        FROM support_app.tickets AS t
        LEFT JOIN support_app.ticket_messages AS m
            ON m.ticket_id = t.ticket_id
        GROUP BY
            t.ticket_id, t.title, t.status,
            t.priority, t.created_by, t.created_at
        ORDER BY t.ticket_id
        """
    )


def load_messages(ticket_id):
    return run_query(
        """
        SELECT message_id, message_text, author, created_at
        FROM support_app.ticket_messages
        WHERE ticket_id = %s
        ORDER BY created_at, message_id
        """,
        (ticket_id,),
    )


def create_ticket(title, priority, created_by):
    return run_write_returning(
        """
        INSERT INTO support_app.tickets
            (title, status, priority, created_by, created_at)
        VALUES
            (%s, 'open', %s, %s, CURRENT_TIMESTAMP)
        RETURNING ticket_id
        """,
        (title, priority, created_by),
    )


def add_message(ticket_id, message_text, author):
    return run_write_returning(
        """
        INSERT INTO support_app.ticket_messages
            (ticket_id, message_text, author, created_at)
        VALUES
            (%s, %s, %s, CURRENT_TIMESTAMP)
        RETURNING message_id
        """,
        (ticket_id, message_text, author),
    )


def update_status(ticket_id, new_status):
    return run_write_returning(
        """
        UPDATE support_app.tickets
        SET status = %s
        WHERE ticket_id = %s
        RETURNING ticket_id, status
        """,
        (new_status, ticket_id),
    )


def delete_ticket(ticket_id):
    """Delete a ticket and its messages together."""
    return run_transaction(
        [
            (
                "DELETE FROM support_app.ticket_messages WHERE ticket_id = %s",
                (ticket_id,),
            ),
            (
                "DELETE FROM support_app.tickets WHERE ticket_id = %s",
                (ticket_id,),
            ),
        ]
    )


# --------------------------------------------------
# Helpers
# --------------------------------------------------

def check_text(label, value, max_length):
    """Return an error message, or None if the value is valid."""
    if not value:
        return f"{label} cannot be empty."
    if len(value) > max_length:
        return f"{label} must be {max_length} characters or fewer."
    return None


def show_database_error(action, error):
    """Show a readable message; keep the technical detail in the app logs."""
    print(f"Database error while trying to {action}: {error}", flush=True)
    st.error(
        f"Could not {action}. Nothing was saved. "
        "Please try again; if it keeps failing, check the app logs."
    )


def finish(message, select_ticket=None):
    """Reload the page from Lakebase and show a success message.

    With select_ticket, the message appears next to that ticket. Without it,
    the message appears at the top of the page.
    """
    if select_ticket is None:
        st.session_state["page_message"] = message
    else:
        st.session_state["ticket_message"] = message
        st.session_state["pending_ticket"] = select_ticket
    st.rerun()


def next_form(name):
    """Give a form new widget keys so that it is empty on the next run."""
    st.session_state[name] = st.session_state.get(name, 0) + 1


def format_time(value):
    return value.strftime("%Y-%m-%d %H:%M:%S")


# --------------------------------------------------
# Page
# --------------------------------------------------

st.set_page_config(page_title="AI Support", page_icon="🎫", layout="wide")

st.title("🎫 AI Support")
st.caption("Internal support tickets, stored in Databricks Lakebase")

if "page_message" in st.session_state:
    st.success(st.session_state.pop("page_message"))


# --------------------------------------------------
# Create a new ticket
# --------------------------------------------------

with st.sidebar:
    st.header("Create a New Ticket")

    form_number = st.session_state.get("ticket_form", 0)

    with st.form(f"create_ticket_form_{form_number}"):
        title = st.text_input("Title").strip()
        priority = st.selectbox(
            "Priority",
            options=list(PRIORITY_LABELS),
            index=1,
            format_func=PRIORITY_LABELS.get,
        )
        created_by = st.text_input("Created by").strip()
        ticket_submitted = st.form_submit_button("Create Ticket")

    if ticket_submitted:
        errors = [
            error
            for error in (
                check_text("Title", title, MAX_TITLE),
                check_text("Created by", created_by, MAX_NAME),
            )
            if error
        ]
        for error in errors:
            st.error(error)

        if not errors:
            try:
                created = create_ticket(title, priority, created_by)
            except psycopg2.Error as error:
                show_database_error("create the ticket", error)
            else:
                next_form("ticket_form")
                finish(
                    f"Ticket #{created['ticket_id']} was created "
                    "and saved to Lakebase.",
                    select_ticket=created["ticket_id"],
                )


# --------------------------------------------------
# Load tickets
# --------------------------------------------------

try:
    tickets = load_tickets()
except psycopg2.Error as error:
    print(f"Database error while loading tickets: {error}", flush=True)
    st.error(
        "Could not load tickets from Lakebase. The database may be "
        "starting up. Refresh the page in a few seconds."
    )
    st.stop()

if not tickets:
    st.info("No support tickets yet. Create the first one in the sidebar.")
    st.stop()

tickets_by_id = {ticket["ticket_id"]: ticket for ticket in tickets}


# --------------------------------------------------
# Statistics
# --------------------------------------------------

columns = st.columns(len(STATUS_LABELS) + 1)
columns[0].metric("All tickets", len(tickets))

for column, (status, label) in zip(columns[1:], STATUS_LABELS.items()):
    column.metric(label, sum(t["status"] == status for t in tickets))


# --------------------------------------------------
# Ticket list and selection
# --------------------------------------------------

# After a write, show the ticket that was changed, whatever the filter was.
pending_ticket = st.session_state.pop("pending_ticket", None)
if pending_ticket in tickets_by_id:
    st.session_state["status_filter"] = "all"
    st.session_state["ticket_selector"] = pending_ticket

# After a browser refresh, reopen the ticket named in the page address.
if "ticket_selector" not in st.session_state:
    ticket_in_url = st.query_params.get("ticket", "")
    if ticket_in_url.isdigit() and int(ticket_in_url) in tickets_by_id:
        st.session_state["ticket_selector"] = int(ticket_in_url)

st.header("Support Tickets")

status_filter = st.radio(
    "Filter by status",
    options=["all", *STATUS_LABELS],
    format_func=lambda status: STATUS_LABELS.get(status, "All"),
    horizontal=True,
    key="status_filter",
)

visible_tickets = [
    ticket
    for ticket in tickets
    if status_filter in ("all", ticket["status"])
]

if not visible_tickets:
    st.info(f"No tickets are {STATUS_LABELS[status_filter].lower()}.")
    st.stop()

st.dataframe(
    [
        {
            "ID": ticket["ticket_id"],
            "Title": ticket["title"],
            "Status": STATUS_LABELS.get(ticket["status"], ticket["status"]),
            "Priority": PRIORITY_LABELS.get(
                ticket["priority"], ticket["priority"]
            ),
            "Messages": ticket["message_count"],
            "Created by": ticket["created_by"],
            "Created": format_time(ticket["created_at"]),
        }
        for ticket in visible_tickets
    ],
    hide_index=True,
)

visible_ids = [ticket["ticket_id"] for ticket in visible_tickets]

if st.session_state.get("ticket_selector") not in visible_ids:
    st.session_state["ticket_selector"] = visible_ids[0]

ticket_id = st.selectbox(
    "Select a ticket",
    options=visible_ids,
    format_func=lambda value: f"#{value} — {tickets_by_id[value]['title']}",
    key="ticket_selector",
)

st.query_params["ticket"] = str(ticket_id)
ticket = tickets_by_id[ticket_id]


# --------------------------------------------------
# Selected ticket
# --------------------------------------------------

st.divider()

if "ticket_message" in st.session_state:
    st.success(st.session_state.pop("ticket_message"))

messages_column, details_column = st.columns([2, 1], gap="large")

with details_column:
    st.subheader("Details")
    st.write(f"**Ticket ID:** {ticket['ticket_id']}")
    st.write(
        f"**Status:** {STATUS_LABELS.get(ticket['status'], ticket['status'])}"
    )
    st.write(
        "**Priority:** "
        f"{PRIORITY_LABELS.get(ticket['priority'], ticket['priority'])}"
    )
    st.write(f"**Created by:** {ticket['created_by']}")
    st.write(f"**Created:** {format_time(ticket['created_at'])}")

    # ---- Update status ----
    st.subheader("Update Status")

    status_options = list(STATUS_LABELS)
    current_status = ticket["status"]

    # The key includes the ticket and its status, so that the box always
    # starts at the status of the ticket on screen, not of the previous one.
    new_status = st.selectbox(
        "Status",
        options=status_options,
        index=(
            status_options.index(current_status)
            if current_status in status_options
            else 0
        ),
        format_func=STATUS_LABELS.get,
        key=f"status_{ticket_id}_{current_status}",
    )

    if st.button("Update Status"):
        if new_status == current_status:
            st.warning(
                f"This ticket is already {STATUS_LABELS[new_status]}. "
                "Choose a different status."
            )
        else:
            try:
                updated = update_status(ticket_id, new_status)
            except psycopg2.Error as error:
                show_database_error("update the status", error)
            else:
                if updated is None:
                    st.error("This ticket no longer exists. Refresh the page.")
                else:
                    old_label = STATUS_LABELS.get(
                        current_status, current_status
                    )
                    finish(
                        f"Ticket #{ticket_id} status changed from "
                        f"{old_label} to {STATUS_LABELS[updated['status']]} "
                        "and saved to Lakebase.",
                        select_ticket=ticket_id,
                    )

    # ---- Delete ticket ----
    with st.expander("Delete ticket"):
        st.write("This also deletes its messages and cannot be undone.")
        confirmed = st.checkbox(
            f"Yes, delete ticket #{ticket_id}",
            key=f"confirm_delete_{ticket_id}",
        )
        if st.button("Delete Ticket", disabled=not confirmed):
            try:
                delete_ticket(ticket_id)
            except psycopg2.Error as error:
                show_database_error("delete the ticket", error)
            else:
                finish(f"Ticket #{ticket_id} and its messages were deleted.")

with messages_column:
    st.subheader(ticket["title"])

    try:
        messages = load_messages(ticket_id)
    except psycopg2.Error as error:
        print(f"Database error while loading messages: {error}", flush=True)
        st.error("Could not load the messages. Refresh the page to try again.")
        st.stop()

    if not messages:
        st.info("No messages yet for this ticket.")

    for message in messages:
        with st.container(border=True):
            st.markdown(
                f"**{message['author']}** · "
                f"{format_time(message['created_at'])}"
            )
            # st.text shows user input literally instead of as Markdown.
            st.text(message["message_text"])

    # ---- Add a message ----
    st.subheader("Add a Message")

    form_number = st.session_state.get("message_form", 0)

    with st.form(f"add_message_form_{ticket_id}_{form_number}"):
        message_text = st.text_area("Message").strip()
        author = st.text_input("Author").strip()
        message_submitted = st.form_submit_button("Send Message")

    if message_submitted:
        errors = [
            error
            for error in (
                check_text("Message", message_text, MAX_MESSAGE),
                check_text("Author", author, MAX_NAME),
            )
            if error
        ]
        for error in errors:
            st.error(error)

        if not errors:
            try:
                add_message(ticket_id, message_text, author)
            except psycopg2.errors.ForeignKeyViolation:
                st.error("This ticket no longer exists. Refresh the page.")
            except psycopg2.Error as error:
                show_database_error("add the message", error)
            else:
                next_form("message_form")
                finish(
                    f"Message added to ticket #{ticket_id} "
                    "and saved to Lakebase.",
                    select_ticket=ticket_id,
                )
