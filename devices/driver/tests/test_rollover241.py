"""Synthetic day change, device progress and office handoff. No real waybills or services."""

import unittest

if __package__:
    from . import test_driver as base
else:
    import test_driver as base


class RolloverTests(unittest.TestCase):
    setUpClass = classmethod(base.DriverTests.setUpClass.__func__)
    tearDownClass = classmethod(base.DriverTests.tearDownClass.__func__)
    tearDown = base.DriverTests.tearDown

    def setUp(self):
        base.DriverTests.setUp(self)
        self.p.evaluate("""()=>{
          window.nowAt=Date.parse('2026-12-31T15:59:30Z');
          Date.now=()=>nowAt;
          const [a,b,c,d]=state.rows;
          state={
            profile:'mock-driver',name:'示例司机',updated:nowAt,proofProtocol:2,
            businessDay:stationDay(),rolloverProtocol:1,officeTasks:[],signPublication:{state:'ready',day:stationDay()},
            rows:[{...a,owner:'me',later:false,claimedDay:stationDay()},
              {...b,owner:'me',later:false,address:a.address,arrived:b.total,claimedDay:stationDay()},
              {...c,owner:'me',signed:true,signedDay:stationDay(),claimedDay:stationDay(-2)},
              {...d,owner:'',claimedDay:''}]
          };
          window.office=structuredClone(state);window.traffic=[];
          window.Driver={
            vault:(s,encrypt)=>encrypt?btoa(encodeURIComponent(s)):decodeURIComponent(atob(s)),
            send(id,action,text) {
              const body=JSON.parse(text);
              traffic.push({action,body});
              const answer=reply=>onOffice(id,JSON.stringify(reply));
              if(action==='list') {
                if(window.offline)return answer({error:'网络中断'});
                for(const item of body.progress||[]){
                  const r=office.rows.find(x=>matchesTask(x,item));
                  if(r&&['later','undo'].includes(item.status))r.later=item.status==='later';
                }
                return answer(office);
              }
              if(action==='proof')return answer({id:window.lostAck?'':body.id,state:body.no?'review':'unmatched'});
              throw Error('unexpected action '+action);
            }
          };
          window.overnight=()=>{nowAt+=40000;office.businessDay=stationDay();
            office.officeTasks=office.rows.filter(r=>r.owner==='me'&&!r.signed).map(({no,version})=>({no,version}));
            office.rows=[];};
          window.queuePhoto=async(r,patch={})=>{
            await saveCapture({id:randomId(),profile:state.profile,no:r.no,version:r.version,
              sign:'example-sign',receipt:'example-receipt',manual:false,...patch});
            await loadPending();
          };
          persist();go('home');
        }""")

    def wait_for_sync(self, count):
        self.p.evaluate("""async count=>{
          for(let n=0;n<100;n++){
            if(traffic.length===count&&!syncing)return;
            await new Promise(resolve=>setTimeout(resolve,10));
          }
          throw Error('未观察到同步完成');
        }""", count)

    def test_card_postpone_is_single_bill_and_persists_explicit_undo(self):
        self.p.evaluate("postponeStop(own()[0].no)")
        self.wait_for_sync(1)
        self.assertEqual(self.p.evaluate("traffic[0].body.progress.map(p=>p.status)"), ["later", "undelivered"])
        self.assertEqual(self.p.evaluate("own().map(laterPhoto)"), [True, False, False])
        self.p.evaluate("""async()=>{
          localStorage.removeItem(tripStorage());forgetTripView();await sync();
        }""")
        self.assertTrue(self.p.evaluate("laterPhoto(own()[0])"))
        self.p.evaluate("()=>{offline=true;undoLater(own()[0]);}")
        self.wait_for_sync(3)
        self.assertEqual(self.p.evaluate("[tab,traffic.at(-1).body.progress[0].status,trip().undo.length]"),
                         ["home", "undo", 1])
        self.p.evaluate("async()=>{offline=false;forgetTripView();await sync()}")
        self.assertEqual(self.p.evaluate("[traffic.at(-1).body.progress[0].status,trip().undo.length,laterPhoto(own()[0])]"),
                         ["undo", 0, False])

    def test_new_day_hides_carryover_before_first_reply_but_keeps_its_evidence(self):
        self.assertEqual(self.p.evaluate("own().length"), 3)
        old = self.p.evaluate("""async()=>{
          await sync();overnight();
          return [own().length,available().length,deliveryProgress()];
        }""")
        self.assertEqual(old[:2], [0, 0])
        self.assertEqual(old[2]["day"], "2027-01-01")
        self.assertEqual(old[2]["previousDay"], "2026-12-31")
        self.assertGreater(old[2]["observedAt"], 0)
        self.assertEqual([row["status"] for row in old[2]["progress"]], ["undelivered"] * 2)
        self.p.evaluate("async()=>{await sync();await sync()}")
        self.assertEqual(self.p.evaluate("traffic.at(-1).body"), {})

    def test_new_day_clears_trip_selection_but_keeps_unsynced_evidence(self):
        result = self.p.evaluate("""async()=>{
          const [a,b]=own();
          changeTrip({pick:[routeMember(a)],held:[routeMember(b)],run:{slots:[]},limit:3,back:true,
            estimate:{km:2},later:[routeMember(a)],undo:[progressKey(b)]});
          overnight();
          const statuses=deliveryProgress().progress.map(p=>p.status);
          const fresh=()=>[trip().pick,trip().held,trip().back,trip().run,trip().estimate,trip().limit];
          const memory=fresh();forgetTripView();const restored=fresh();
          office.rows=[{...b,no:'R00000002410',claimedDay:stationDay()}];await sync();
          return [statuses,memory,restored,selectedTickets().map(r=>r.no)];
        }""")
        empty = [None, [], False, None, None, None]
        self.assertEqual(result, [["later", "undo"], empty, empty, ["R00000002410"]])

    def test_legacy_pick_survives_only_while_a_matching_task_is_current(self):
        result = self.p.evaluate("""()=>{
          const [a,b]=own(),saved={...trip(),pick:[routeMember(a)],back:true,later:[routeMember(b)]};
          delete saved.day;
          localStorage.setItem(tripStorage(),vault(JSON.stringify(saved),true));forgetTripView();
          const current=[selectedTickets().length,trip().back];
          overnight();forgetTripView();
          return [current,trip().pick,trip().back,deliveryProgress().progress.map(p=>p.status)];
        }""")
        self.assertEqual(result, [[1, True], None, False, ["unknown", "later"]])

    def test_interrupted_or_unverified_phone_cannot_confirm_a_return(self):
        self.assertEqual(self.p.evaluate("""async()=>{
          const first=state.rows[0];
          changeTrip({later:[routeMember(first)]});await sync();
          window.dispatchEvent(new Event('offline'));overnight();
          return deliveryProgress().progress.map(p=>p.status);
        }"""), ["later", "unknown"])

    def test_reconnected_inflight_request_cannot_confirm_continuity(self):
        self.assertEqual(self.p.evaluate("""async()=>{
          const send=Driver.send;
          Driver.send=(...args)=>{window.dispatchEvent(new Event('offline'));send(...args)};
          await sync();overnight();
          return deliveryProgress().progress.map(p=>p.status);
        }"""), ["unknown", "unknown"])

    def test_only_the_observed_assignment_can_be_released(self):
        self.assertEqual(self.p.evaluate("""async()=>{
          await sync();state.rows[0].version++;overnight();
          const crossing=deliveryProgress().progress.map(p=>p.status);
          loginGeneration++;
          return [crossing,deliveryProgress().progress.map(p=>p.status)];
        }"""), [["unknown", "undelivered"], ["unknown", "unknown"]])

    def test_prior_day_without_continuity_and_unmatched_photos_are_held(self):
        self.assertEqual(self.p.evaluate("""async()=>{
          await sync();nowAt+=91000;
          const stale=deliveryProgress().progress.map(p=>p.status);
          nowAt-=91000;await queuePhoto({no:'',version:0});
          const unknown=deliveryProgress().progress.map(p=>p.status);
          await queuePhoto(own()[0]);
          delete state.rolloverProtocol;delete state.businessDay;
          return [stale,unknown,deliveryProgress().progress.map(p=>p.status)];
        }"""), [["unknown", "unknown"], ["unknown", "unknown"], ["pending", "unknown"]])

    def test_hidden_task_upload_reuses_photo_id_and_never_signs_automatically(self):
        sent = self.p.evaluate("""async()=>{
          await queuePhoto(own()[0]);await queuePhoto(own()[1],{profile:'other-driver'});
          overnight();window.lostAck=true;await sync();
          const held=pending.length;window.lostAck=false;await sync();await sync();
          const proofs=traffic.filter(x=>x.action==='proof').map(x=>x.body);
          return [held,pending.length,own().length,proofs,(await storeProof('getAll')).length,
                  traffic[0].body.progress.map(p=>p.status)];
        }""")
        self.assertEqual(sent[:3], [1, 0, 0])
        self.assertEqual(sent[4:], [1, ["pending", "unknown"]])
        self.assertEqual(len(sent[3]), 2)
        self.assertEqual(sent[3][0], sent[3][1])
        self.assertTrue(sent[3][0]["manual"])
        self.assertEqual(sent[3][0]["receipt"], "example-receipt")

    def test_upgrade_recovers_only_the_old_local_missing_assignment_block(self):
        result = self.p.evaluate("""async()=>{
          const [a,b]=own();
          const stale={blocked:'STALE_TASK',error:'运单已取消或改派，请联系办公室核对'};
          await queuePhoto(a,stale);
          const id=pending[0].id;
          await queuePhoto(b,{...stale,error:'接单状态已变化，请同步清单'});
          await queuePhoto(a,{...stale,profile:'other-driver'});
          overnight();
          // The old app already saved the next day's list without these assignments.
          state.rows=[];delete state.rolloverProtocol;delete state.officeTasks;
          persist();await loadPending();window.lostAck=true;await sync();
          const held=pending.length;
          window.lostAck=false;await sync();await sync();
          return [id,held,pending.map(p=>p.no),b.no,(await storeProof('getAll')).length,
                  traffic.filter(x=>x.action==='proof').map(x=>x.body)];
        }""")
        photo_id, held, remaining, refused, saved, uploads = result
        self.assertEqual([held, remaining, saved], [2, [refused], 2])
        self.assertEqual(len(uploads), 2)
        self.assertEqual(uploads[0], uploads[1])
        self.assertEqual(uploads[0]["id"], photo_id)
        self.assertEqual(uploads[0]["receipt"], "example-receipt")
        self.assertTrue(uploads[0]["manual"])
        self.assertNotIn("blocked", uploads[0])
        self.assertNotIn("error", uploads[0])

    def test_upgrade_does_not_recover_any_other_assignment(self):
        self.assertEqual(self.p.evaluate("""async()=>{
          await queuePhoto(own()[0],{blocked:'STALE_TASK',error:'运单已取消或改派，请联系办公室核对'});
          overnight();office.officeTasks[0].version++;await sync();
          return [pending[0].blocked,traffic.some(x=>x.action==='proof')];
        }"""), ["STALE_TASK", False])

    def test_draft_and_unmatched_proof_block_automatic_return_after_midnight(self):
        self.assertEqual(self.p.evaluate("""async()=>{
          await sync();
          await queuePhoto(own()[0],{blocked:'DRAFT'});
          await queuePhoto({no:'',version:0},{receipt:null});
          overnight();await sync();
          return [traffic[1].body.progress.map(x=>x.status),pending.map(p=>p.blocked),
                  traffic.filter(x=>x.action==='proof').map(x=>x.body.no),state.unmatched.length];
        }"""), [["pending", "unknown"], ["DRAFT"], [""], 1])

    def test_reassignment_or_unconfirmed_draft_does_not_authorize_upload(self):
        self.assertEqual(self.p.evaluate("""async()=>{
          await queuePhoto(own()[0]);await queuePhoto(own()[1],{blocked:'DRAFT'});
          overnight();office.officeTasks[0].version++;await sync();
          return [pending.map(p=>p.blocked).sort(),traffic.some(x=>x.action==='proof')];
        }"""), [["DRAFT", "STALE_TASK"], False])

    def test_old_task_never_marks_new_assignment_as_delivered(self):
        self.assertEqual(self.p.evaluate("""async()=>{
          const r=own()[0];await queuePhoto(r);office.officeTasks=[{no:r.no,version:r.version}];
          office.rows[0].version++;await sync();
          return [pending.length,delivered(own()[0]),traffic.filter(e=>e.action==='proof').length];
        }"""), [0, False, 1])
