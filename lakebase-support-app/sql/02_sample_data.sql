-- Sample data for a NEW database: three tickets with two messages each.
-- It does nothing when the tickets table already has rows.

WITH new_tickets AS (
    INSERT INTO support_app.tickets (title, status, priority, created_by)
    SELECT v.title, v.status, v.priority, v.created_by
    FROM (VALUES
        ('Cannot access company dashboard', 'open',        'high',   'alice'),
        ('Data pipeline failing overnight', 'in_progress', 'high',   'bob'),
        ('Printer connection issue',        'resolved',    'medium', 'charlie')
    ) AS v (title, status, priority, created_by)
    WHERE NOT EXISTS (SELECT 1 FROM support_app.tickets)
    RETURNING ticket_id, title
)
INSERT INTO support_app.ticket_messages (ticket_id, message_text, author)
SELECT t.ticket_id, m.message_text, m.author
FROM (VALUES
    (1, 'Cannot access company dashboard', 'I receive an error when trying to log in.', 'alice'),
    (2, 'Cannot access company dashboard', 'We are checking the authentication logs.', 'support_team'),
    (3, 'Data pipeline failing overnight', 'The nightly job has failed twice this week.', 'bob'),
    (4, 'Data pipeline failing overnight', 'We are reviewing the job logs.', 'support_team'),
    (5, 'Printer connection issue', 'The printer is no longer visible on my workstation.', 'charlie'),
    (6, 'Printer connection issue', 'The printer driver was updated and the issue is resolved.', 'support_team')
) AS m (position, title, message_text, author)
JOIN new_tickets AS t ON t.title = m.title
ORDER BY m.position;
