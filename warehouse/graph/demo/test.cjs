// Optional UI regression. Requires Playwright and Microsoft Edge on the test host.
const { chromium } = require('playwright')
const assert = require('node:assert/strict')

async function test() {
  const browser = await chromium.launch({channel:'msedge',headless:true})
  try {
    const page = await browser.newPage({viewport:{width:1280,height:920}})
    const errors = []
    page.on('pageerror',e=>errors.push(e.message))
    const response = () => page.waitForResponse(r=>r.url().endsWith('/query'),{timeout:120000})
    const first = response()
    await page.goto('http://127.0.0.1:18765/')
    await first
    await page.waitForSelector('tbody tr')
    async function query(q,override={}) {
      await page.selectOption('#query',q)
      for (const [key,value] of Object.entries(override)) await page.fill('[name='+key+']',value)
      const waiting = response()
      await page.click('button')
      const data = await (await waiting).json()
      await page.waitForSelector('button:enabled')
      assert.equal(data.ok,true,JSON.stringify(data.error))
      assert.equal(data.query_id,q)
      assert.equal(await page.locator('tbody tr').count(),data.rows.length)
      const bars = ['B08','B09','B10','S02','G03'].includes(q)
      assert.equal(await page.locator('.row').count(),bars ? Math.min(8,data.rows.length) : 0)
      console.log(q,JSON.stringify(override),data.rows.length)
      return data.rows
    }
    for(const q of ['B01','B02','B05','B06','B07','B08','B09','B10','B11','S01','S02','S03','G03']){
      const rows = await query(q)
      assert.ok(rows.length)
      if(q==='G03'){
        assert.equal(rows[0].review_count,864)
        assert.ok((await page.locator('.row').first().innerText()).includes(rows[0].person3_name))
      }
    }
    const [empty]=await query('S01',{tconst:'tt0036474'})
    assert.deepEqual([empty.entity_id,empty.review_count,empty.avg_rating],['E0307554066',0,null])
    assert.ok((await page.locator('tbody').innerText()).includes('—'))
    assert.equal((await query('S01',{tconst:'tt9425846'}))[0].entity_id,'E0570088933')
    assert.deepEqual(await query('S01',{tconst:'tt_NOT_FOUND'}),[])
    assert.deepEqual(await query('G03',{genre_id:'G_UNKNOWN'}),[])
    assert.deepEqual(errors,[])
    console.log('PASS 13 queries + 4 UI cases')
  } finally { await browser.close() }
}
test().catch(e=>{ console.error(e); process.exitCode=1 })
