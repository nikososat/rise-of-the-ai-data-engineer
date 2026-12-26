-- Read-only checks used for the submission screenshots. Run one at a time.

-- A. Primary keys, foreign key and checks that exist in the database
SELECT
    conrelid::regclass AS table_name,
    conname AS constraint_name,
    pg_get_constraintdef(oid) AS definition
FROM pg_constraint
WHERE conrelid IN (
    'support_app.tickets'::regclass,
    'support_app.ticket_messages'::regclass
)
AND contype IN ('p', 'f', 'c')
ORDER BY table_name, contype DESC;

-- B. Newest ticket with its messages: run it before and after using the app
SELECT
    t.ticket_id,
    t.title,
    t.status,
    t.priority,
    t.created_by,
    t.created_at AS ticket_created_at,
    m.message_id,
    m.message_text,
    m.author,
    m.created_at AS message_created_at
FROM support_app.tickets AS t
LEFT JOIN support_app.ticket_messages AS m ON m.ticket_id = t.ticket_id
WHERE t.ticket_id = (SELECT MAX(ticket_id) FROM support_app.tickets)
ORDER BY m.message_id;
