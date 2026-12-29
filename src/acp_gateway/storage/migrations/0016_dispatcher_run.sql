-- Only the generation observed during a live enrollment may be claimed.
-- No grant, key, credential verifier or pending command is stored here.
CREATE TABLE dispatcher_run (
    slot INTEGER PRIMARY KEY CHECK (slot=1),
    generation TEXT NOT NULL CHECK (length(generation)=32 AND generation NOT GLOB '*[^a-f0-9]*'),
    pid INTEGER NOT NULL CHECK (pid > 0),
    phase TEXT NOT NULL CHECK (phase IN ('starting','ready','maintenance','stopped'))
);
