import ast, pathlib, unittest, types, json
ROOT=pathlib.Path(__file__).resolve().parents[1]
P=ROOT/'server/app/handlers/single_mode_team.py'
class Tests(unittest.TestCase):
 def setUp(self):
  self.tree=ast.parse(P.read_text()); self.queued=[]
  self.ns=dict(PURE_PASSION_KEY='active',PAL_EVENT_CTX_KEY='pal',_PAL_FIRST_EVENT_ID=1,
   pal_cards=types.SimpleNamespace(pure_passion_conditions=lambda:{101,102},pure_passion_card=lambda c:c+1000,pure_passion_end_story=lambda c:800001001,pure_passion_condition=lambda c:c-1000,wire_ids=lambda c,s:(c,1)),
   _career_has_failed=lambda s:False,_career_ctx_pending=lambda s,e:False,
   _queue_pal_event=self.queue,_pal_card_entry=lambda s,c:{},_sync_pal_evaluation=lambda *a:None,
   conditions=types.SimpleNamespace(remove=lambda ci,c:ci['chara_effect_id_array'].remove(c)))
  names={'_pure_passion_effects','_queue_expired_passion','_pal_ctxs','_pal_ctx_for','_commit_pal_event'}
  exec(compile(ast.Module(body=[n for n in self.tree.body if isinstance(n,ast.FunctionDef) and n.name in names],type_ignores=[]),str(P),'exec'),self.ns)
 def queue(self,r,s,career,card,sid,kind):
  self.queued.append(card);s.setdefault('pal',[]).append(dict(card_id=card,story_id=sid,kind=kind));return True
 def test_expiry_and_reload(self):
  s={'active':{'101':5,'102':5}}; ci={'turn':6,'chara_effect_id_array':[7,101,102]}; career={'data':{'chara_info':ci}}
  q=self.ns['_queue_expired_passion'];q({},s,career);q({},s,career)
  self.assertEqual(self.queued,[1101]);self.assertEqual(ci['chara_effect_id_array'],[7,101,102]);s=json.loads(json.dumps(s))
  self.ns['_commit_pal_event'](s,ci,0,story_id=800001001);self.assertEqual(ci['chara_effect_id_array'],[7,102]);self.assertNotIn('101',s['active'])
  q({},s,career);self.assertEqual(self.queued,[1101,1102]);self.ns['_commit_pal_event'](s,ci,0,story_id=800001001);self.assertEqual(ci['chara_effect_id_array'],[7]);self.assertEqual(s['active'],{})
 def test_not_expired(self):
  s={'active':{'101':6}};ci={'turn':6};self.assertEqual(self.ns['_pure_passion_effects'](s,ci,6),[]);self.assertEqual(ci['chara_effect_id_array'],[101])
 def test_context(self):
  for name in ('_pal_event_entry','_queue_pal_event','_maybe_fire_shared_beat','_maybe_fire_outing_event','_maybe_fire_chara_random_event','_serve_support_pick'):
   f=next(n for n in self.tree.body if isinstance(n,ast.FunctionDef) and n.name==name)
   calls=[n for n in ast.walk(f) if isinstance(n,ast.Call) and isinstance(n.func,ast.Attribute) and n.func.attr=='career_event_entry'];self.assertTrue(calls,name)
   for c in calls:self.assertTrue(any(k.arg=='chara_info' for k in c.keywords),name)
if __name__=='__main__':unittest.main()
