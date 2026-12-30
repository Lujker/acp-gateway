/* Embedded in record_radio.py. Only accept successful measure_pc.py --json output.
   Local evidence is supplied by the observer. No files or clipboard APIs are read. */
function pcReading(text, study, maxCounter) {
  "use strict";
  const bad = "invalid";
  function need(test, error = bad) {
    if (!test) throw error;
  }
  function fields(obj, names) {
    const keys = names.split(" ");
    need(obj && typeof obj === "object" && !Array.isArray(obj));
    need(Object.keys(obj).length === keys.length && keys.every((k) => Object.hasOwn(obj, k)));
  }
  function integer(raw, min, max) {
    need(typeof raw === "string" && /^(0|[1-9][0-9]{0,18})$/.test(raw));
    const value = BigInt(raw);
    need(value >= BigInt(min) && value <= BigInt(max));
    return value;
  }
  const time = (raw) => Number(integer(raw, 0, 86400000));
  try {
    // All keys and labels are plain ASCII without escapes. Quote decimal
    // tokens *before* JSON.parse, including byte counts larger than 2^53.
    // The round trip rejects duplicate keys, quoted numbers and extra text.
    need(text.length <= 4096 && !text.includes("\\"));
    const exact = text.replace(/"[^"]*"|[0-9]+/g, (s) => (s.startsWith('"') ? s : '"' + s + '"'));
    const data = JSON.parse(exact);
    need(JSON.stringify(data).replace(/"([0-9]+)"/g, "$1") === text.replace(/[ \n\t\r]/g, ""));
    fields(data, "schema evidence requested_s slack_ms bounds power traffic reason");
    need(data.schema === "1" && data.evidence === "local-pc-interval");
    const { bounds: b, power: p, traffic: t } = data;
    fields(p, "schema evidence requested_s source meter first last ms pair reason");
    fields(t, "schema evidence requested_s source meter confirmed loopback ms rx tx bytes reason");
    need(
      p.schema === "1" &&
        p.evidence === "local-battery" &&
        t.schema === "1" &&
        t.evidence === "local-interface",
    );
    need(
      data.reason === null && t.loopback === false && p.reason === null && t.reason === null,
      "incomplete",
    );
    const win = study.pair === "android-windows";
    need(
      (win || study.pair === "android-linux") &&
        p.source === (win ? "winrt-aggregate" : "sysfs") &&
        t.source === (win ? "dotnet-ip" : "sysfs") &&
        p.meter === (win ? "remaining-mWh" : "remaining-uWh") &&
        t.meter === "interface" &&
        p.meter === study.meters.peer &&
        t.meter === study.meters.traffic,
      "source",
    );
    const requested = Number(integer(data.requested_s, 1, 3600)) * 1000;
    need(p.requested_s === data.requested_s && t.requested_s === data.requested_s);
    const slack = time(data.slack_ms);
    fields(b, "inner_ms outer_ms start_span_ms end_span_ms");
    const inner = time(b.inner_ms),
      outer = time(b.outer_ms);
    const start = time(b.start_span_ms),
      end = time(b.end_span_ms);
    const powerMs = time(p.ms),
      trafficMs = time(t.ms);
    need(
      slack === study.plan.slack_ms &&
        requested <= inner &&
        outer <= requested + slack &&
        inner <= powerMs &&
        powerMs <= outer &&
        inner <= trafficMs &&
        trafficMs <= outer &&
        trafficMs <= inner + end &&
        inner + end <= trafficMs + 1 &&
        trafficMs + start <= outer &&
        outer <= trafficMs + start + 1,
      "timing",
    );

    need(Array.isArray(p.pair) && p.pair.length === 2);
    for (const [i, point] of [p.first, p.last].entries()) {
      fields(point, "state external remaining saver scope");
      need(point.external === false && point.state === "discharging" && p.pair[i] === point.remaining);
      need(
        win
          ? point.scope === "aggregate" && ["disabled", "on", "off"].includes(point.saver)
          : ["system", "operator-confirmed"].includes(point.scope) && point.saver === null,
      );
    }
    need(p.first.scope === p.last.scope && p.first.saver === p.last.saver);
    need(integer(p.pair[0], 1, 2147483647) > integer(p.pair[1], 1, 2147483647));
    const rx = integer(t.rx, 0, maxCounter),
      tx = integer(t.tx, 0, maxCounter);
    need(rx + tx === integer(t.bytes, 0, maxCounter));
    need(typeof t.confirmed === "boolean" && (t.confirmed || (rx > 0n && tx > 0n)));
    return { values: [...p.pair, p.ms, t.bytes, t.ms], inner, outer };
  } catch (reason) {
    return { error: typeof reason === "string" ? reason : bad };
  }
}
