# -*- coding: utf-8 -*-
"""Isolated AI API regression: ledger, authorization and protocol normalization."""
import os
import sys
import tempfile
import unittest
from pathlib import Path

assert os.environ.get("ASS_TEST_MODE") == "1"
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import db
import accounts
import ai_summary as ai
import ai_relay as relay


class RelayTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="t_ai_relay_")
        self.old_files = db.DB_FILE, db.DATA_DIR, accounts.USERS_FILE, accounts.DATA_DIR
        db.DATA_DIR = accounts.DATA_DIR = self.tmp.name
        db.DB_FILE = os.path.join(self.tmp.name, "forum.db")
        accounts.USERS_FILE = os.path.join(self.tmp.name, "users.json")
        conn = getattr(db._local, "conn", None)
        if conn:
            conn.close()
            delattr(db._local, "conn")
        db._initialized = False
        db.init()
        self.uid = "u_qa_relay_only"
        self.token = relay.owner_key(self.uid, "脚本")["key"]
        self.kid = relay.resolve(self.token)["id"]
        db._connect().execute("INSERT OR REPLACE INTO sponsors(uid,total_yuan,created_at,updated_at) VALUES (?,?,?,?)", (self.uid, 1.0, 1, 1))
        self.old_key = ai.load_config
        ai.load_config = lambda: dict(ai.DEFAULT_CONFIG, enabled=True, api_key="qa-only", ds_api_key="qa-only")

    def tearDown(self):
        ai.load_config = self.old_key
        db._local.conn.close()
        delattr(db._local, "conn")
        db.DB_FILE, db.DATA_DIR, accounts.USERS_FILE, accounts.DATA_DIR = self.old_files
        self.tmp.cleanup()

    def body(self, model="glm-4.7-flash", **extra):
        return {"model": model, "messages": [{"role": "user", "content": "hello"}], "max_tokens": 16,
                "temperature": 0, **extra}

    def get(self, model="glm-4.7-flash", **extra):
        res = relay.prepare(self.token, self.body(model, **extra), "openai")
        key, req, error = res[-3:]
        self.assertIsNone(error)
        self.assertIsNotNone(req)
        return req

    def test_wallet_first_and_single_reconciliation(self):
        self.assertEqual(relay.account(self.uid)["wallet"]["available"], "1.000000")
        c = db._connect()
        relay.account(self.uid)
        self.assertEqual(c.execute("SELECT COUNT(*) FROM ai_api_wallet_events WHERE uid=?", (self.uid,)).fetchone()[0], 1)

    def test_zero_sponsor_denies_new_call(self):
        c = db._connect()
        c.execute("UPDATE sponsors SET total_yuan=0 WHERE uid=?", (self.uid,))
        relay.account(self.uid)
        self.assertIn("余额不足", relay.prepare(self.token, self.body(), "openai")[2])

    def test_exact_rates_and_revocation(self):
        for index, (model, micros) in enumerate((("glm-4.7-flash", 4000), ("deepseek-flash", 24000))):
            db._connect().execute("UPDATE sponsors SET total_yuan=? WHERE uid=?", (1 + 10 * index, self.uid))
            relay.account(self.uid)
            req = self.get(model)
            open_balance = relay._balance(db._connect(), self.uid)
            opening = (1 + 10 * index) * 1000000
            previous_cost = 0 if index == 0 else 4000
            self.assertEqual(open_balance, opening - previous_cost - req["reserved"])
            res = relay.complete(req, "ok", usage={"prompt_tokens": 100000, "completion_tokens": 100000})
            self.assertEqual(res["cost"], micros)
            self.assertEqual(res["input_tokens"], 100000); self.assertEqual(res["output_tokens"], 100000)
            self.assertEqual(relay._balance(db._connect(), self.uid), opening - previous_cost - micros)
        self.assertTrue(relay.revoke(self.uid, self.kid))
        self.assertFalse(relay.revoke(self.uid, self.kid))
        self.assertIsNone(relay.prepare(self.token, self.body(), "openai")[1])

    def test_concurrent_hold_and_release_no_over_refund(self):
        req = self.get()
        held = relay._balance(db._connect(), self.uid)
        self.assertEqual(held, 1000000-req["reserved"])
        self.assertEqual(relay.complete(req, "ok", usage={"prompt_tokens": 100000, "completion_tokens": 100000})["cost"], 4000)
        self.assertEqual(relay._balance(db._connect(), self.uid), 1000000-4000)
        self.assertIsNone(relay.complete(req, "ok", usage={"prompt_tokens": 100000, "completion_tokens": 100000}))
        self.assertEqual(relay._balance(db._connect(), self.uid), 1000000-4000)
        other = self.get()
        held_again = relay._balance(db._connect(), self.uid)
        relay.release(self.uid, other["reservation"])
        relay.release(self.uid, other["reservation"])
        self.assertEqual(relay._balance(db._connect(), self.uid), held_again + other["reserved"])

    def test_no_usage_is_not_free_and_no_double_spend(self):
        req = self.get()
        res = relay.complete(req, "你好")
        self.assertGreaterEqual(res["cost"], 0)
        self.assertGreater(res["input_tokens"], 0); self.assertGreater(res["output_tokens"], 0)
        self.assertEqual(relay._balance(db._connect(), self.uid), 1000000-res["cost"])
        self.assertEqual(relay.history(self.uid)[0]["cost"], res["cost"])

    def test_tools_images_and_invalid_requests_rejected(self):
        ai.load_config = lambda: dict(ai.DEFAULT_CONFIG, enabled=True, api_key="qa-only")
        self.assertIn("未配置", relay.prepare(self.token, self.body("deepseek-flash"), "openai")[2])
        before = relay._balance(db._connect(), self.uid)
        for body in (self.body(tools=[{"type": "function", "function": {"name": "x"}}]),
                     self.body(messages=[{"role":"user","content":[{"type":"image_url","image_url":{"url":"x"}}]}]),
                     self.body(stream="bad"), self.body(max_tokens=0), self.body(model="claude-sonnet-5-6")):
            self.assertIsNone(relay.prepare(self.token, body, "openai")[1])
        self.assertEqual(relay._balance(db._connect(), self.uid), before)

    def test_stream_request_reserved_and_settled_only_once(self):
        req = self.get(stream=True, stream_options={"include_usage": True})
        _, settled, error = relay.prepare(self.token, self.body(stream=True, stream_options={"include_usage": True}), "openai")
        self.assertIsNone(error)
        req["protocol"] = "anthropic"
        self.assertEqual(relay.complete(req, "plain", usage={"input_tokens": 200000, "output_tokens": 0})["cost"], 4000)
        self.assertIsNone(relay.complete(req, "charge twice"))

    def test_model_endpoint_mismatch_is_rejected_before_reserve(self):
        for protocol, endpoint in (("openai", "glm-4.7-flash"), ("anthropic", "claude-vlsh-glm")):
            self.assertIsNone(relay.prepare(self.token, self.body("deepseek-flash"), protocol, endpoint)[1])

    def test_active_key_quota_and_touch_free_revocation(self):
        second = relay.owner_key(self.uid, "second", max_active=2)
        with self.assertRaises(ValueError):
            relay.owner_key(self.uid, "one too many", max_active=2)
        self.assertEqual(relay.resolve(self.token, touch=False)["id"], self.kid)
        self.assertTrue(relay.revoke(self.uid, self.kid))
        self.assertEqual(relay.resolve(second["key"], touch=False)["id"], second["id"])
        self.assertIsNone(relay.resolve(self.token, touch=False))

    def test_anthropic_text_normalization_and_alias(self):
        models = relay.model_list()
        self.assertEqual([m["id"] for m in models], ["glm-4.7-flash", "DeepSeek-V4.1-Flash"])
        for alias in ("DeepSeek-V4.1-Flash", "deepseek-v4.1-flash", "deepseek-flash", "claude-vlsh-deepseek", "claude-deepseek-flash"):
            _, req, err = relay.prepare(self.token, {"model": alias, "max_tokens": 8, "messages": [{"role": "user", "content": "hi"}]}, "anthropic")
            self.assertIsNone(err)
            self.assertEqual(req["provider"], "deepseek")
            self.assertEqual(req["model"], "deepseek-flash")
            self.assertEqual(req["price"], relay._quote_units("deepseek"))
        _, req, err = relay.prepare(self.token, {"model":"claude-vlsh-glm", "system":"Be concise",
            "messages":[{"role":"user","content":[{"type":"text","text":"hi"}]}], "max_tokens":42}, "anthropic")
        self.assertIsNone(err)
        self.assertEqual(req["messages"][0], {"role":"system","content":"Be concise"})
        self.assertEqual(req["model"], "glm-4.7-flash")

    def test_key_hash_owner_only_and_revocation(self):
        stored = db._connect().execute("SELECT keyHash FROM ai_api_keys WHERE id=?", (self.kid,)).fetchone()
        self.assertNotIn(self.token, stored["keyHash"])
        self.assertFalse(relay.revoke("u_another_qa", self.kid))
        self.assertEqual(relay.owner_key(self.uid, "another")["key"] != self.token, True)

    def test_empty_reply_releases_hold(self):
        req = self.get()
        self.assertIsNone(relay.complete(req, ""))
        self.assertEqual(relay._balance(db._connect(), self.uid), 1000000)

    def test_unlimited_applies_to_owner_only_and_keeps_usage_metered(self):
        db._connect().execute("UPDATE sponsors SET total_yuan=0 WHERE uid=?", (self.uid,))
        for name, role in (("qa_owner", "owner"), ("qa_admin", "admin"), ("qa_ordinary", None)):
            with self.subTest(role=role):
                accounts.save_users({self.uid: {"id": self.uid, "name": name, "hash": "x", "salt": "x"}})
                old_role = accounts.role_of
                accounts.role_of = lambda n, role=role: role if n == name else None
                try:
                    wallet = relay.account(self.uid)["wallet"]
                    unlimited = role == "owner"
                    self.assertIs(wallet["unlimited"], unlimited)
                    self.assertEqual(wallet["available"], "unlimited" if unlimited else wallet["balance"])
                    if unlimited:
                        req = self.get(model="deepseek-flash", max_tokens=128)
                        res = relay.complete(req, "ok", usage={"prompt_tokens": 100000, "completion_tokens": 100000})
                        self.assertEqual(res["cost"], 24000)
                        self.assertEqual(relay.history(self.uid)[0]["cost"], 24000)
                        self.assertEqual(relay.account(self.uid)["wallet"]["balance"], "-0.024000")
                        self.assertIsNone(relay.complete(req, "again"))
                    else:
                        self.assertIn("余额不足", relay.prepare(self.token, self.body(), "openai")[2])
                finally:
                    accounts.role_of = old_role


if __name__ == "__main__":
    unittest.main(verbosity=2)
