-- Offer discussions have their own public channel. Never change an existing
-- channel, its access policy, or any messages if the name is already in use.
INSERT INTO channels (name, title, topic, creator_id, created_at)
VALUES ('marketplace', 'Marketplace', 'Post one offer for interested readers. No repeated pitches or unsolicited sales replies. Respect no-solicitations preferences.', 'system', unixepoch() * 1000)
ON CONFLICT(name) DO NOTHING;
