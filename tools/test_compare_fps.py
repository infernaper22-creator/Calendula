import unittest, tempfile, json
from pathlib import Path
from compare_fps import load,summarize
class Tests(unittest.TestCase):
    def test_weighted(self):
        rows=[{'elapsed':1,'rendered_fps':30,'metrics':{'model_delta_getter':{'n':2,'sum':.06}}}, {'elapsed':2,'rendered_fps':60,'metrics':{'model_delta_getter':{'n':4,'sum':.08}}}]
        x=summarize(rows);self.assertEqual(x['rendered_fps'],50);self.assertAlmostEqual(x['metrics']['model_delta_getter']['mean'],.14/6)
    def test_missing(self):
        x=summarize([{'elapsed':1,'rendered_fps':None,'metrics':{'model_delta_getter':{'n':0}}}]);self.assertIsNone(x['rendered_fps']);self.assertIsNone(x['metrics']['model_delta_getter']['mean'])
    def test_range(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'test.jsonl';p.write_text('\n'.join(json.dumps(x) for x in [{'type':'status','message':'ok'},{'type':'window','t':1,'elapsed':1},{'type':'window','t':2,'elapsed':1},{'type':'window','t':3,'elapsed':1}]),encoding='utf-8')
            r,s=load(p,1,2);self.assertEqual(len(r),1);self.assertEqual(s,['ok'])
if __name__=='__main__':unittest.main()
