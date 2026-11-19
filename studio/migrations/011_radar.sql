CREATE TABLE youtube_priorities (
 video_id TEXT PRIMARY KEY REFERENCES youtube_catalog(video_id) ON DELETE CASCADE,
 score REAL NOT NULL
);
