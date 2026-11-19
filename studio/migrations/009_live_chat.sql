CREATE TABLE youtube_chats (
 video_id TEXT PRIMARY KEY REFERENCES youtube_catalog(video_id), chat_id TEXT NOT NULL, next_token TEXT NOT NULL,
 next_poll BIGINT NOT NULL, state TEXT NOT NULL, lease TEXT NOT NULL
);

