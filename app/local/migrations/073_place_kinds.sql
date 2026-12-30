-- What a favourite place is for: a salon, a doctor, travel for work, a vacation. Only added. The words for each are in app/local/places/saved.py.
ALTER TABLE saved_places ADD COLUMN IF NOT EXISTS category TEXT NOT NULL DEFAULT 'other';
