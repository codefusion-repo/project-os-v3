// Use an isolated Playwright page serving the compiled lifecycle fixture.
import assert from 'node:assert/strict';

export async function checkPauseOwner(page, session) {
  await page.evaluate(() => { window.saved = window.luchtarQA; });
  const call = action => page.evaluate(
    ([id, action]) => window.saved(id, action, 1), [session, action],
  );
  const half = x => page.screenshot({clip: {x, y: 0, width: 210, height: 320}});
  assert.equal(await call('bind'), 'normal:0');
  assert.equal(await call('pause'), 'paused:0');
  await page.waitForTimeout(120);
  const paused = await half(0);
  const empty = await half(210);
  assert(paused.equals(await half(0)));
  await page.mouse.click(30, 30);
  await page.waitForTimeout(400);
  const second = await half(210);
  assert(!second.equals(empty), 'the second game did not mount');
  assert.equal(await call('step'), 'stale');
  assert.equal(await page.evaluate(() => window.luchtarQA === null), true);
  let moved = false;
  for (let i = 0; i < 12 && !moved; i++) {
    await page.waitForTimeout(150);
    moved = !paused.equals(await half(0));
  }
  assert(moved, 'QA left its original game paused');
  assert(second.equals(await half(210)), 'QA resumed another game');
}
