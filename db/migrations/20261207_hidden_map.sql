-- 既にある D1 に「隠れもやもやマップ」の項目とテーブルを足す（2026-12-07）。
-- 新しく作る DB は db/schema.sql だけでよい（同じ内容が入っている）。1 回だけ流すこと（ALTER TABLE は 2 回流すとエラーになる）。
--   npx wrangler d1 execute factor-map-db --remote --file=db/migrations/20261207_hidden_map.sql

ALTER TABLE diagnoses ADD COLUMN tips_variant TEXT
  CHECK (tips_variant IN ('aware','hidden','other','generic','no_data'));
ALTER TABLE diagnoses ADD COLUMN tips_snapshot_at TEXT;

CREATE TABLE IF NOT EXISTS hidden_map_snapshots (
  scope        TEXT NOT NULL CHECK (scope IN ('prod','test')),
  generated_at TEXT NOT NULL,
  body         TEXT NOT NULL,
  PRIMARY KEY (scope, generated_at)
);
