import asyncio
import base64
import os
import struct
import time
import unittest
from unittest.mock import patch

import msgpack

import test_idle_jobs
from app import accounts, idle_jobs as jobs, state
from app.handlers import idle_single_mode as idle


class IdleHTTPTests(unittest.TestCase):
    def test_http_status_while_due_end_waits(self):
        import httpx
        import socket
        import uvicorn
        from app import main, crypto
        from Crypto.Cipher import AES
        from Crypto.Util.Padding import pad, unpad
        import threading
        import uuid
        vid = str(1+int(uuid.uuid4().hex[:12],16)%999999999999)
        entered, release = threading.Event(), threading.Event()
        udid = b"\x91"*16
        def req(payload,sid):
            key=os.urandom(32)
            header=crypto.HEAD+sid+udid+os.urandom(32)
            packed=msgpack.packb(payload,use_bin_type=True)
            plain=pad(struct.pack("<I",len(packed))+packed,16)
            return base64.b64encode(struct.pack("<I",len(header))+header+AES.new(key,AES.MODE_CBC,crypto._iv_for(udid)).encrypt(plain)+key)
        def decode(response):
            raw=base64.b64decode(response.content)
            plain=unpad(AES.new(raw[-32:],AES.MODE_CBC,crypto._iv_for(udid)).decrypt(raw[:-32]),16)
            return msgpack.unpackb(plain[4:],raw=False,strict_map_key=False)
        def simulate(viewer, info, **kw):
            entered.set()
            release.wait(5)
            full=state.get_state(viewer)
            full["single_mode_team"]["data"]["chara_info"]["turn"]=78
            state.save_state(viewer,full)
            return {"completed":True,"turn":78}
        fixture=test_idle_jobs.IdleJobsTests()
        job=fixture.seed(vid)
        accounts.touch(vid,"test-http-sid")
        sid=accounts._expected_wire_sid("test-http-sid")
        # Exercise the actual TCP/HTTP server, not just an in-process handler.
        sock=socket.socket()
        sock.bind(("127.0.0.1",0))
        port=sock.getsockname()[1]
        server=uvicorn.Server(uvicorn.Config(main.app,host="127.0.0.1",port=port,
                                             lifespan="off",log_level="warning"))
        thread=threading.Thread(target=server.run,kwargs={"sockets":[sock]},daemon=True)
        async def run():
            async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}",trust_env=False) as client:
                # The pending result does not roll its SID until dispatch.
                end=asyncio.create_task(client.post("/idle_single_mode/end",content=req({"viewer_id":int(vid)},sid)))
                await asyncio.sleep(.2)
                self.assertFalse(end.done())
                started=time.monotonic()
                # Publicly supported same-profile status endpoint, real dispatch.
                res=await client.post("/idle_single_mode/status",content=req({"viewer_id":int(vid)},sid))
                self.assertEqual(res.status_code,200)
                self.assertEqual(decode(res)["data_headers"]["result_code"],1)
                latency=time.monotonic()-started
                print(f"Concurrent encrypted HTTP status: {latency*1000:.1f} ms")
                self.assertLess(latency,.7)
                if end.done():
                    self.assertEqual(decode(await end)["data_headers"]["result_code"],201)
                else:
                    end.cancel()
                    with self.assertRaises(asyncio.CancelledError):
                        await end
                # Reconnect/retry with latest SID; hold the simulation until
                # the new request has demonstrably entered the async wait.
                next_sid=accounts._expected_wire_sid(decode(res)["data_headers"]["sid"])
                retry=asyncio.create_task(client.post("/idle_single_mode/end",content=req({"viewer_id":int(vid)},next_sid)))
                await asyncio.sleep(.15)
                self.assertFalse(retry.done())
                release.set()
                finished=decode(await retry)
                self.assertEqual(finished["data_headers"]["result_code"],1)
                self.assertEqual(finished["data"]["end_info"]["chara_info"]["turn"],78)
        try:
            thread.start()
            for _ in range(100):
                if server.started:
                    break
                time.sleep(.025)
            self.assertTrue(server.started)
            with patch.object(idle.independent_training_controller,"simulate",simulate), \
                 patch.object(idle,"_account_reward_snapshot",return_value={}):
                jobs.submit(vid,job)
                self.assertTrue(entered.wait(3))
                asyncio.run(run())
                for _ in range(100):
                    if not jobs.active(state.load_lazy_key(vid,jobs.KEY)):
                        break
                    time.sleep(.025)
                self.assertTrue(state.load_lazy_key(vid,jobs.KEY)["simulation_complete"])
        finally:
            release.set()
            jobs.shutdown()
            state.delete_state(vid)
            accounts.delete_account(vid)
            server.should_exit=True
            thread.join(5)
            sock.close()
