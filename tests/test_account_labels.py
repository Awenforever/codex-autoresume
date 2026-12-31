"""Human-readable account labels for switch logs and panel history."""

import base64
import json
import os
import tempfile
import unittest

from codex_autoresume import account_labels as al


def _jwt(claims: dict) -> str:
    def enc(obj):
        raw = json.dumps(obj).encode("utf-8")
        return base64.urlsafe_b64encode(raw).decode().rstrip("=")
    return enc({"alg": "none"}) + "." + enc(claims) + ".sig"


class AccountLabelsTest(unittest.TestCase):
    def _files(self, cc_accounts=None, id_claims=None):
        d = tempfile.mkdtemp(prefix="cxr-labels-")
        cc = os.path.join(d, "cc.json")
        auth = os.path.join(d, "auth.json")
        if cc_accounts is not None:
            with open(cc, "w", encoding="utf-8") as f:
                json.dump({"accounts": cc_accounts}, f)
        if id_claims is not None:
            with open(auth, "w", encoding="utf-8") as f:
                json.dump({"tokens": {"id_token": _jwt(id_claims),
                                      "access_token": "x"}}, f)
        else:
            open(auth, "w").close()
        return cc, auth

    def test_cc_switch_metadata_preferred(self):
        cc, auth = self._files(
            cc_accounts={"a": {"chatgpt_account_id": "3f0e1b71-aaaa",
                               "email": "work@example.com",
                               "workspace_name": "Work Space",
                               "access_token": "secret"}},
            id_claims={"email": "personal@example.com",
                       "https://api.openai.com/auth": {
                           "chatgpt_account_id": "3f0e1b71-aaaa"}})
        self.assertEqual(
            al.resolve_label("3f0e1b71-aaaa", auth, "team", cc),
            "Work Space · work@example.com（team）")
        self.assertEqual(
            al.resolve_label("3f0e1b71-aaaa", auth, None, cc),
            "Work Space · work@example.com")

    def test_id_token_fallback_requires_matching_account(self):
        d = tempfile.mkdtemp(prefix="cxr-labels-")
        cc = os.path.join(d, "no-cc.json")
        auth = os.path.join(d, "auth.json")
        claims = {"email": "me@example.com",
                  "https://api.openai.com/auth": {
                      "chatgpt_account_id": "acc-1"}}
        with open(auth, "w", encoding="utf-8") as f:
            json.dump({"tokens": {"id_token": _jwt(claims)}}, f)
        self.assertEqual(al.resolve_label("acc-1", auth, "plus", cc),
                         "me@example.com（plus）")
        self.assertIsNone(al.resolve_label("acc-2", auth, "plus", cc))

    def test_missing_files_return_none(self):
        self.assertIsNone(al.resolve_label(
            "acc", "/no/such/auth.json", "plus", "/no/such/cc.json"))

    def test_enrich_event_log_rewrites_prefixes(self):
        events = [
            {"kind": "account_switch",
             "zh": "额度账号切换：3f0e1b… → ce08d2…（plus）",
             "en": "Quota account switched: 3f0e1b… -> ce08d2… (plus)"},
            {"kind": "reset_primary", "zh": "x 3f0e1b…", "en": "x"},
        ]
        cat = {"3f0e1b71-aaaa": "Work · w@example.com",
               "ce08d2d4-bbbb": "p@example.com"}
        self.assertEqual(al.enrich_event_log(events, cat), 1)
        self.assertIn("Work · w@example.com", events[0]["zh"])
        self.assertIn("p@example.com", events[0]["en"])
        self.assertEqual(events[1]["zh"], "x 3f0e1b…")

    def test_enrich_skips_ambiguous_prefixes(self):
        events = [{"kind": "account_switch",
                   "zh": "额度账号切换：abcdef… → x…", "en": "x"}]
        self.assertEqual(
            al.enrich_event_log(events, {"abcdef11": "A", "abcdef22": "B"}), 0)
        self.assertIn("abcdef…", events[0]["zh"])


if __name__ == "__main__":
    unittest.main()
