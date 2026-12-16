"""Collection boundaries, atomic finalization and product-grain attribution."""
import json
from pathlib import Path
import sqlite3
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

TASK=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(TASK/'tools'))
import collection_membership as cm
import entity_merge_etl as etl


def product(asin,title,**fields):
    return dict(asin=asin,title=title,raw_title=title,content_class='movie',imdb_title_type='movie',
                page_status='valid_product',identity_flags=[],field_lineage={},evidence_id=1,source_sha256='test-fixture',**fields)


class CollectionTests(unittest.TestCase):
    def test_pack_boundaries(self):
        two=cm.inspect(product('A','101 Dalmatians (Widescreen) & 102 Dalmatians (Full Screen) - 2 Pack'))
        self.assertEqual([m['title'] for m in two['members']],['101 Dalmatians','102 Dalmatians'])
        self.assertEqual(two['status'],'members_listed')
        self.assertEqual(cm.inspect(product('B','Double Feature: Film A & Film B'))['status'],'members_listed')
        self.assertEqual([m['title'] for m in cm.inspect(product('B','Film A & Film B - Double Feature'))['members']],['Film A','Film B'])
        self.assertEqual([m['title'] for m in cm.inspect(product('B','2 Pack: Film A & Film B'))['members']],['Film A','Film B'])
        for title in ['Shock Corridor (The Criterion Collection)','Melody Time: Disney Gold Classic Collection',
                      'Film: 2','Siegfried & Roy: The Magic Box [VHS]','Film A / Film B']:
            self.assertIsNone(cm.inspect(product('N',title)),title)
        for title in ['Terence Davies Trilogy','A & B - 3 Pack','Box Set','Double Feature: One Title',
                      'Film A & Film A - 2 Pack','Film A & Film B - 2 Pack Extras',
                      '1 Pack Set includes Film A and Film B']:
            self.assertEqual(cm.inspect(product('U',title))['members'],[],title)
        self.assertEqual(cm.inspect(product('E','Episodes 1 & 2 - 2 Pack'))['status'],'episodic_review')
        nonfilm=product('X','Double Feature: Album A & Album B');nonfilm['content_class']='non_movie'
        self.assertEqual(cm.inspect(nonfilm)['members'],[])

    def test_transaction_identity_and_relationship_grain(self):
        c=sqlite3.connect(':memory:',isolation_level=None);c.row_factory=sqlite3.Row
        self.addCleanup(c.close)
        c.executescript((TASK/'sql/04_entity_merge.sql').read_text(encoding='utf-8'))
        c.execute("INSERT INTO run VALUES ('test','{}',4)")
        c.execute("INSERT INTO phase VALUES ('movie',0,0,0)")
        c.execute("INSERT INTO phase VALUES ('person',0,0,0)")
        # Known standalone movie plus two explicitly listed titles with a
        # homonym. Even a unique same-title standalone movie is NOT auto-linked.
        products=[product('S','Film A'), product('S2','Film A'),
                  product('C','Film A & Film B - 2 Pack'), product('U','Unknown Trilogy')]
        for i,p in enumerate(products,1):
            # Simulate collections with NO successful enrichment: retain input
            # and source-listed components; never pretend enrichment succeeded.
            c.execute('INSERT INTO product VALUES (?,?,?,NULL,NULL,NULL,NULL,?)',
                      (i,p['asin'],int(p['asin'] in {'S','S2'}),json.dumps(p)))
            package=cm.inspect(p)
            if package:c.execute('INSERT INTO collection_product VALUES (?,?,?,?)',
                                 (p['asin'],package['status'],package['reason'],json.dumps(package)))
        c.execute("INSERT INTO decision VALUES ('movie','S2','S','suggest_merge','fixture','{}',1,NULL,NULL)")
        original=cm.materialize
        def fail_after_writes(*args):
            original(*args);raise RuntimeError('injected finalization failure')
        with patch.object(cm,'materialize',side_effect=fail_after_writes):
            with self.assertRaisesRegex(RuntimeError,'injected'):etl.finalize(SimpleNamespace(phase='movie'),c)
        self.assertEqual(c.execute('SELECT count(*) FROM movie').fetchone()[0],0)
        self.assertEqual(c.execute('SELECT count(*) FROM product_movie').fetchone()[0],0)
        self.assertEqual(c.execute("SELECT finalized FROM phase WHERE name='movie'").fetchone()[0],0)
        etl.finalize(SimpleNamespace(phase='movie'),c)
        self.assertEqual(c.execute('SELECT count(*) FROM movie').fetchone()[0],3)
        self.assertEqual(c.execute("SELECT count(*) FROM product_movie WHERE asin='C'").fetchone()[0],2)
        self.assertEqual(c.execute("SELECT count(*) FROM product_movie WHERE asin='U'").fetchone()[0],0)
        self.assertEqual(c.execute('SELECT count(*) FROM product_outcome').fetchone()[0],4)
        self.assertEqual(c.execute("SELECT mapped_movie_count FROM product_outcome WHERE asin='C'").fetchone()[0],2)
        standalone=c.execute("SELECT movie_id FROM product_movie WHERE asin='S'").fetchone()[0]
        self.assertEqual(c.execute('SELECT count(*) FROM product_movie WHERE movie_id=?',(standalone,)).fetchone()[0],2)
        self.assertFalse(c.execute("SELECT 1 FROM product_movie WHERE asin='C' AND movie_id=?",(standalone,)).fetchone())
        # Ordinary versions share their movie. A bundle's aggregate credits do
        # not become credits for every listed component.
        for i,asin in enumerate(['S','C'],1):
            cr=dict(cid=asin+'|actor|x',asin=asin,name='An Actor',role='actor')
            c.execute('INSERT INTO credit VALUES (?,?,?,NULL,NULL,NULL,?)',(i,cr['cid'],asin,json.dumps(cr)))
        etl.finalize(SimpleNamespace(phase='person'),c)
        self.assertEqual(c.execute('SELECT count(*) FROM movie_person').fetchone()[0],1)
        self.assertEqual(c.execute('SELECT count(*) FROM relationship_evidence').fetchone()[0],1)
        # A naive join would duplicate collection reviews. The supported review
        # projection keeps the two products' own reviews and omits the bundle.
        c.execute('CREATE TEMP TABLE review(asin,rating)')
        c.executemany('INSERT INTO review VALUES (?,?)',[('S',5),('S2',3),('C',1),('U',2)])
        self.assertEqual(c.execute('SELECT count(*) FROM review').fetchone()[0],4)
        self.assertEqual(c.execute('SELECT count(*) FROM review r JOIN review_movie_attribution a USING(asin)').fetchone()[0],2)
        self.assertEqual(c.execute('SELECT avg(rating) FROM review r JOIN review_movie_attribution a USING(asin)').fetchone()[0],4)
        before=c.execute('SELECT count(*) FROM product_movie').fetchone()[0]
        etl.finalize(SimpleNamespace(phase='movie'),c)
        self.assertEqual(c.execute('SELECT count(*) FROM product_movie').fetchone()[0],before)
        self.assertFalse(c.execute('PRAGMA foreign_key_check').fetchall())


if __name__=='__main__':unittest.main(verbosity=2)
