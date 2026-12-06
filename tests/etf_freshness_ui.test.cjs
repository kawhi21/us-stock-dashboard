const { readFileSync } = require('node:fs');
const assert = require('node:assert/strict');
const { test } = require('node:test');
const vm = require('node:vm');

for (const file of ['index.html', 'investment-decision-assistant.html']) {
  test(file + ' renders stale and fresh ETFs and clears previous decisions on legacy payload', () => {
    const page = readFileSync(file, 'utf8');
    const start = page.indexOf('// ETF quote rendering starts here');
    const end = page.indexOf('async function loadRealSyncData', start);
    assert.ok(start > 0 && end > start);
    assert.ok(page.includes('id="tltQuote"') && page.includes('id="gldQuote"'));
    const elements = { tltQuote: {}, gldQuote: {} };
    const context = {
      MKT: {},
      document: { getElementById: id => elements[id] ?? null },
      makeSyncedSnapshot: () => ({}),
    };
    for (const name of [
      'onQdiiTickerChange', 'updateDynamicMarketCopy', 'renderStrip', 'runSimulation',
      'renderAdvisor', 'calcPyramid', 'calcSmartDCA', 'diagnosePortfolio', 'renderCycleClock',
      'calcMultiAsset', 'updateAlertPreview', 'updateERP', 'renderMemo', 'renderJournal',
    ]) context[name] = () => {};
    vm.runInNewContext(page.slice(start, end), context);
    const session = '2026-12-04';
    const quote = (close, tradeDate, stale, source = 'yahoo_finance_daily_close') =>
      ({ close, tradeDate, stale, source });

    context.applySyncedMarketData({
      lastTradeDate: session, tlt: null, gld: null,
      etfQuotes: { tlt: quote(79.87, '2026-12-03', true),
                   gld: quote(342.82, '2026-12-03', true, 'previous_snapshot') },
    }, 'fixture');
    assert.match(elements.tltQuote.textContent, /79\.87 · 2026-12-03 · 数据滞后/);
    assert.match(elements.gldQuote.textContent, /342\.82 · 2026-12-03 · 数据滞后/);
    assert.equal(context.MKT.tlt, null);
    assert.equal(context.MKT.gld, null);

    context.applySyncedMarketData({
      lastTradeDate: session, tlt: 80.51, gld: 346.91,
      etfQuotes: { tlt: quote(80.51, session, false), gld: quote(346.91, session, false) },
    }, 'fixture');
    assert.match(elements.tltQuote.textContent, /80\.51 · 2026-12-04 · 收盘/);
    assert.match(elements.gldQuote.textContent, /346\.91 · 2026-12-04 · 收盘/);
    assert.equal(context.MKT.tlt, 80.51);
    assert.equal(context.MKT.gld, 346.91);

    context.applySyncedMarketData({
      lastTradeDate: session, tlt: 79.87, gld: 342.82,
      etfQuotes: { tlt: quote(79.87, '2026-12-03', false),
                   gld: quote(342.82, session, false, 'previous_snapshot') },
    }, 'fixture');
    assert.match(elements.tltQuote.textContent, /数据滞后/);
    assert.match(elements.gldQuote.textContent, /数据滞后/);
    assert.equal(context.MKT.tlt, null);
    assert.equal(context.MKT.gld, null);

    context.applySyncedMarketData({ lastTradeDate: session, tlt: 79.87, gld: 342.82 }, 'legacy');
    assert.match(elements.tltQuote.textContent, /待核验/);
    assert.match(elements.gldQuote.textContent, /待核验/);
    assert.equal(context.MKT.tlt, null);
    assert.equal(context.MKT.gld, null);
  });
}
