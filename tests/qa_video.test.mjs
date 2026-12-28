import assert from "node:assert/strict";
import test from "node:test";
import {follow} from "../tools/qa_video.mjs";

const frame = n => ({frame_id: String(n), remaining_ms: 30000,
    frames: [{sample_ms: n, png_base64: "synthetic"}]});

test("render before requesting the next frame and never replay input", async () => {
    const events = [];
    const gesture = {frame_id: "previous"};
    const exchange = async request => {
        assert.equal(request.job_id, "demo");
        assert.equal(request.samples, 1);
        assert.equal(request.gesture, events.length ? undefined : gesture);
        events.push("request");
        return frame(events.length);
    };
    const last = await follow(exchange, "demo", 2, async () => events.push("render"), gesture);
    assert.equal(last.frame_id, "3");
    assert.deepEqual(events, ["request", "render", "request", "render"]);
});

test("stop on a repeated, expired or missing image without retry", async () => {
    for (const bad of [frame(1), {...frame(2), remaining_ms: 0}, {}]) {
        let displayed = 0;
        let calls = 0;
        const page = {...frame(1), frames: Array(4).fill(frame(1).frames[0])};
        await assert.rejects(follow(async () => ++calls === 1 ? page : bad,
            "demo", 5, () => displayed++), /STALE/);
        assert.deepEqual([calls, displayed], [2, 4]);
    }
    await assert.rejects(follow(async () => ({}), "demo", 1, () => {}, {}), /UNCONFIRMED/);
});
