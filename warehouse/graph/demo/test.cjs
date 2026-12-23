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
      // G03 defaults differ between the standalone and shared query catalogs.
      const rows = await query(q, q==='G03' ? {genre_id:'G_DRAMA'} : {})
      assert.ok(rows.length)
      if(q==='G03'){
        assert.equal(rows[0].review_count,864)
        assert.ok((await page.locator('.row').first().innerText()).includes(rows[0].person3_name))
      }
    }
    for (const [keyword, id] of [['罗马假日','EB00003CXCD'], ['霸王别姬','E6303187196'],
                                  ['阿凡达','EB002VPE1AW'], ['致命魔术','EB000L212HC']]) {
      const rows=await query('B05',{keyword})
      assert.deepEqual(rows.map(r=>r.entity_id),[id])
      assert.equal(await page.inputValue('[name=keyword]'),keyword)
      assert.ok((await page.locator('tbody').innerText()).includes(rows[0].display_title))
      assert.ok(await page.locator('#trail').isVisible())
      assert.equal(await page.locator('#products code').count(),rows[0].product_count)
      assert.equal(await page.locator('.trace strong').last().textContent(),rows[0].review_count+' 条评论')
      if(keyword==='致命魔术'){
        assert.deepEqual(await page.locator('#products code').allTextContents(),
                         ['B000L212HC · 0 条评论','B000LC55F2 · 497 条评论'])
        if(process.env.R4_B05_SCREENSHOT)await page.screenshot({path:process.env.R4_B05_SCREENSHOT,fullPage:true})
      }
    }
    const hp=await query('B05',{keyword:'哈利·波特',limit:'100'})
    assert.equal(hp.length,48)
    assert.ok(await page.locator('#trail').isHidden())
    assert.deepEqual(await query('B05',{keyword:'Harry Potter',limit:'100'}),hp)
    const [empty]=await query('S01',{tconst:'tt0036474'})
    assert.deepEqual([empty.entity_id,empty.review_count,empty.avg_rating],['E0307554066',0,null])
    assert.ok((await page.locator('tbody').innerText()).includes('—'))
    assert.equal((await query('S01',{tconst:'tt9425846'}))[0].entity_id,'E0570088933')
    assert.deepEqual(await query('S01',{tconst:'tt_NOT_FOUND'}),[])
    assert.deepEqual(await query('G03',{genre_id:'G_UNKNOWN'}),[])
    assert.deepEqual(errors,[])
    console.log('PASS 13 queries + 4 UI cases + 6 B05 title searches')
  } finally { await browser.close() }
}
test().catch(e=>{ console.error(e); process.exitCode=1 })
