import ast, pathlib, unittest, types, math, random
ROOT=pathlib.Path(__file__).resolve().parents[1]
class Tests(unittest.TestCase):
 def test_duel(self):
  p=ROOT/'server/app/handlers/single_mode_events.py'
  tree=ast.parse(p.read_text(encoding='utf-8'))
  start=next(i for i,n in enumerate(tree.body) if isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and t.id=='DUEL_EVENT_ID' for t in n.targets))
  ns=dict(math=math,random=random,STAT_KEYS=('speed','stamina','power','guts','wiz'))
  exec(compile(ast.Module(body=tree.body[start:],type_ignores=[]),str(p),'exec'),ns)
  for mode,sid in [(0,400001043),(1,400001418)]:
   e=ns['duel_event_entry']([5,3,4],short_cut_state=mode)
   self.assertEqual(e['story_id'],sid)
   self.assertEqual([x['select_index'] for x in e['event_contents_info']['choice_array']],[1,1,1])
  for won,amount,sp in [(True,10,30),(False,5,15)]:
   ns['_duel_won']=lambda *a:won
   ci={'speed':100,'skill_point':0}
   ns['resolve_duel'](ci,1,1)
   self.assertEqual(ci['speed'],100+amount); self.assertEqual(ci['skill_point'],sp)
 def test_syntax(self):
  ast.parse((ROOT/'server/app/handlers/single_mode_team.py').read_text(encoding='utf-8'))
if __name__=='__main__': unittest.main()
