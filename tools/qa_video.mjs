// Deliver each frame immediately. Bound the session and never replay a gesture.
export async function follow(exchange, jobId, count, display, gesture = null) {
    if (!Number.isInteger(count) || count < 1 || count > 120) {
        throw new RangeError("Invalid frame budget");
    }
    let previous = -1;
    let last;
    while (count) {
        const samples = gesture ? 1 : Math.min(4, count);
        const request = {job_id: jobId, samples, interval_ms: 0};
        if (gesture) request.gesture = gesture;
        const start = Date.now();
        const reply = await exchange(request);
        const received = Date.now();
        if (!reply?.frame_id || reply.frame_id === last?.frame_id || reply.frames?.length !== samples ||
            !Number.isFinite(reply.remaining_ms) || received < start || reply.remaining_ms <= received - start) {
            throw new Error(gesture ? "VISUAL_UNCONFIRMED" : "VISUAL_STALE_FRAME");
        }
        last = {frame_id: reply.frame_id, expires: start + reply.remaining_ms};
        for (const frame of reply.frames) {
            if (!frame?.png_base64 || !Number.isSafeInteger(frame.sample_ms) ||
                frame.sample_ms < previous || Date.now() >= last.expires) {
                throw new Error("VISUAL_STALE_FRAME");
            }
            previous = frame.sample_ms;
            await display(frame, {received, roundTripMs: received - start});
        }
        if (Date.now() >= last.expires) throw new Error("VISUAL_STALE_FRAME");
        count -= samples;
        gesture = null;
    }
    return last;
}
