/* Embedded in record_radio.py. Only accept completed Android meter intervals.
   The observed delta catches inconsistent transcription, not the source of the text. */
function androidReading(text, maxCounter) {
  "use strict";
  const bad = { error: "android" };
  if (text.length > 96) return bad;
  const fields = text.trim().split(" ");
  const [tag, first, last, ms, used, saver] = fields;
  if (fields.length !== 6 || tag !== "ACP-NWH1" || !["1", "0"].includes(saver)) return bad;
  if (![first, last, ms, used].every((v) => /^[1-9][0-9]{0,18}$/.test(v))) return bad;
  if (BigInt(first) > BigInt(maxCounter) || BigInt(first) - BigInt(last) !== BigInt(used)) return bad;
  if (BigInt(ms) > 86400000n) return bad;
  return { values: [first, last, ms], used, saver: saver === "1" };
}
