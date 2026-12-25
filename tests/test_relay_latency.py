"""A batch may time connection setup but may never authenticate to the landing service."""
import sys
import threading
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"manager"))
import cbox_manager as m


class RelayLatency(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.multiple(m,_probe_stopped={},_probe_workers={}))
        self.body={"batch":"a"*32,"relayId":"clash:"+"1"*32}
        self.activate=self.enterContext(patch.object(m.cbox_clash,"activate"))
        self.relay={"host":"127.0.0.1","port":20000}
        self.worker=MagicMock(relay_error="")
        self.activate.return_value.__enter__.return_value=(self.relay,self.worker)

    def test_relay_only_uses_same_target_without_a_save_token(self):
        with patch.object(m,"proxies",side_effect=AssertionError), patch.object(m,"_verify_https",return_value=180) as tls:
            result=m.relay_latency(dict(self.body,host="unsafe.invalid",port=1))
            self.assertEqual(result,{"ok":True,"latency":180})
            tls.assert_called_once_with(self.relay,self.worker,fixed_target=True)
        with patch.object(m,"_tunnel",side_effect=TimeoutError) as tunnel:
            self.assertFalse(m.relay_latency(self.body)["ok"])
            tunnel.assert_called_once_with(self.relay,"www.gstatic.com",443,timeout=7)

    def test_landing_negotiates_without_sending_credentials(self):
        px={"id":"saved","host":"landing.invalid","port":3000,"user":"secret","pass":"private","type":"socks5"}
        sock=MagicMock()
        with patch.object(m,"proxies",return_value=[px]),patch.object(m,"_tunnel",return_value=(sock,9)) as tunnel:
            body=dict(self.body,proxyId="saved",host="ignored",port=80)
            sock.recv.return_value=b"\x05\x02"
            result=m.relay_latency(body)
            self.assertTrue(result["ok"])
            self.assertEqual(set(result),{"ok","latency"})
            tunnel.assert_called_once_with(self.relay,"landing.invalid",3000,timeout=7,is_relay=True)
            sock.sendall.assert_called_once_with(b"\x05\x01\x02")
            sock.recv.return_value=b"\x05\xff"
            self.assertFalse(m.relay_latency(body)["ok"])
            self.assertEqual(sock.sendall.call_count,2)

    def test_bad_id_and_non_socks_landing_never_start_a_worker(self):
        with patch.object(m,"proxies",return_value=[{"id":"a","type":"http"}]):
            for data in ({},dict(self.body,batch="bad"),dict(self.body,proxyId="gone"),dict(self.body,proxyId="a")):
                self.assertFalse(m.relay_latency(data)["ok"])
        self.activate.assert_not_called()

    def test_stopping_a_batch_terminates_only_its_workers_and_ignores_late_results(self):
        other=MagicMock()
        m._probe_workers[other]="b"*32
        ready=threading.Event()
        released=threading.Event()
        self.worker.terminate.side_effect=released.set
        def run(key,doh,on_start,landing):
            on_start(self.worker)
            ready.set()
            released.wait(2)
            return {"ok":True,"latency":7}
        results=[]
        with patch.object(m,"test_relay",side_effect=run) as probe:
            t=threading.Thread(target=lambda:results.append(m.relay_latency(self.body)))
            t.start()
            self.assertTrue(ready.wait(2))
            self.assertTrue(m.relay_latency(self.body,stop=True)["ok"])
            t.join(3)
            self.assertFalse(results[0]["ok"])
            self.assertFalse(m.relay_latency(self.body)["ok"])
            probe.assert_called_once()
        self.worker.terminate.assert_called_once()
        other.terminate.assert_not_called()
        self.assertEqual(list(m._probe_workers),[other])
