import ast, pathlib, unittest, math, random, types
ROOT=pathlib.Path(__file__).resolve().parents[1]
E=ROOT/'server/app/handlers/single_mode_events.py'
T=ROOT/'server/app/handlers/single_mode_team.py'
class Tests(unittest.TestCase):
 def test_rewards(self):
  tree=ast.parse(E.read_text(encoding='utf-8')); start=next(i for i,n in enumerate(tree.body) if isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and t.id=='DUEL_EVENT_ID' for t in n.targets)); ns=dict(math=math,random=random,STAT_KEYS=('speed','stamina','power','guts','wiz'))
  exec(compile(ast.Module(body=tree.body[start:],type_ignores=[]),str(E),'exec'),ns)
  for lv in range(1,6):
   for stat,key in ns['_STAT_IDX_TO_KEY'].items():
    for won in (True,False):
     ns['_duel_won']=lambda *a:won
     ci={key:100,'skill_point':0}; preview=ns['duel_preview']([stat],lv)[0 if won else 1]['gain_param_array']; result=ns['resolve_duel'](ci,stat,lv)
     self.assertEqual(preview,result['choice_reward_array'][0]['gain_param_array']); self.assertEqual(ci[key]-100,next(x['effect_value_1'] for x in preview if x['effect_value_0']==stat)); self.assertEqual(ci['skill_point'],30 if won else 15)
     self.assertEqual(ci[key]-100,({1:10,2:12}.get(lv,17) if won else {1:5,2:5}.get(lv,10)))
 def test_facilities(self):
  tree=ast.parse(E.read_text(encoding='utf-8')); names={'_has_meek','meek_facility','meek_duel_offered','happy_meek_facility'}; ns={'_URA_FACILITY_COMMANDS':[101,105,102,103,106],'MAX_DUELS':5}; exec(compile(ast.Module(body=[n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name in names],type_ignores=[]),str(E),'exec'),ns)
  f=ns['happy_meek_facility']; offers=[f(t,[2001]) for t in range(25)]; self.assertEqual(sum(x is not None for x in offers),10)
  for fac in ns['_URA_FACILITY_COMMANDS']: self.assertEqual(offers.count(fac),2)
  self.assertIsNone(f(1,[])); self.assertIsNone(f(1,[2001],6)); self.assertIsNone(f(1,[2001],1,1))
 def test_narrative(self):
  tree=ast.parse(T.read_text(encoding='utf-8')); n=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='_resolve_duel'); n.decorator_list=[]
  for won in (True,False):
   ns={'single_mode_events':types.SimpleNamespace(VERSUS_LEVEL_KEY='level',DUEL_LAST_TURN_KEY='last',resolve_duel=lambda *a:{'won':won}),'_duel_choice_to_stat':lambda c,o:c}; exec(compile(ast.Module(body=[n],type_ignores=[]),str(T),'exec'),ns); state={'level':2}; r=ns['_resolve_duel'](state,{},types.SimpleNamespace(payload={'facility':101,'stat_options':[1],'versus_level':2}),1,8); self.assertEqual(r['duel_select_index'],1 if won else 3); self.assertEqual(state['level'],3 if won else 2); self.assertEqual(state['last'],8)
if __name__=='__main__': unittest.main()
