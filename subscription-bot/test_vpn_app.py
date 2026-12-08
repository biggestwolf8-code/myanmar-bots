#!/usr/bin/env python3
"""Stubbed tests for the WireGuard VPN APK wiring (no token, no network).

Run from this directory:  python3 test_vpn_app.py

Covers:
  - product page leads with the download section: Android APK, computer
    WireGuard and iPhone WireGuard buttons in that order, then trial
    and the 4 buy plans; the lead line names all three platforms
  - vpnapk callback sends the APK file
  - vpnpc / vpnios callbacks show the official WireGuard download
    instructions (verified links) and explain the .conf files arrive
    with the code on purchase / trial — no branded computer/iOS app
  - vpntrial / vpnok deliveries send 4 .conf + APK + welcome message,
    with the app section only when the code was registered with the
    vpn-api (and an admin warning when it was not)
  - /vpnprovision admin command: usage on wrong args, unknown plan
    rejected, valid input provisions with the right plan label and an
    empty telegram_id, failures and app-registration failures are
    reported, non-admin messages are ignored
  - manual no-order delivery: 📦 Deliver offers the four WireGuard VPN
    plan buttons (+ typed fallback); tapping a plan provisions with the
    same call as vpnok: and delivers the configs to the customer, a
    failure keeps the receipt pending, non-admin taps are ignored
  - vpn.provision() registers the code with the vpn-api (stubbed HTTP),
    and renew()/revoke() mirror the change there
  - four-node SERVERS: provision returns 4 configs with fake hosts,
    skips host=None nodes cleanly (provision/revoke/resync), IP pools
    are per-node and independent, and /api/login lists only live nodes
  - vpn-api /api/admin/register + /api/login round-trip (Flask test client)
  - the shipped APK is the verified v3 build (SHA-256)
"""
import hashlib
import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

os.environ["BOT_TOKEN"] = "test-token"
os.environ["ADMIN_CHAT_ID"] = "111"

import requests  # noqa: E402  (patched below; bot.py uses requests.post)
import vpn as vpn_mod  # noqa: E402
import bot  # noqa: E402

EXPECTED_APK_SHA256 = (
    "77ec3d190ec901805ac697f4fab74e9d0cb8000e70e39662581e3da161eea51b")
EXPECTED_APK_SIZE = 16960199
EXPECTED_CLAUDE_APK_SIZE = 21289
EXPECTED_GPT_APK_SIZE = 21289


class FakeResp:
    def __init__(self, payload=None):
        self._payload = payload if payload is not None else {"ok": True}
        self.text = json.dumps(self._payload)

    def json(self):
        return self._payload


class TelegramRecorder:
    """Stand-in for requests.post: records every Telegram call."""

    def __init__(self):
        self.calls = []  # (method, data, files_info)

    def post(self, url, data=None, files=None, json=None, timeout=None):
        method = url.rsplit("/", 1)[-1]
        files_info = {}
        if files:
            for key, val in files.items():
                name = val[0]
                body = val[1]
                content = body.read() if hasattr(body, "read") else body
                files_info[key] = (name, len(content))
        self.calls.append((method, data or json or {}, files_info))
        if method == "forwardMessage":
            # Telegram returns the forwarded message; forward_to_admin
            # needs result.message_id to map the reply back to the customer.
            return FakeResp({"ok": True, "result": {"message_id": 777}})
        return FakeResp()

    def documents(self):
        return [c for c in self.calls if c[0] == "sendDocument"]

    def messages(self):
        return [c for c in self.calls if c[0] == "sendMessage"]

    def edits(self):
        return [c for c in self.calls if c[0] == "editMessageText"]


def fake_result(app_registered=True):
    configs = {}
    for srv in ("singapore", "japan", "uk", "usa"):
        configs[srv] = ("[Interface]\nPrivateKey = dGVzdA==\nAddress = "
                        f"10.8.0.9/32\n\n[Peer]\nPublicKey = c2VydmVy\n"
                        "Endpoint = 149.28.150.78:443\nAllowedIPs = 0.0.0.0/0\n")
    return {"code": "VPN-123456", "configs": configs,
            "expires_at": "2026-12-18T00:00:00+00:00",
            "plan": "1 Month / 1 Device", "app_registered": app_registered}


class BotApkTests(unittest.TestCase):
    def setUp(self):
        self.tg = TelegramRecorder()
        self.patch_post = mock.patch.object(requests, "post",
                                            side_effect=self.tg.post)
        self.patch_post.start()
        self.addCleanup(self.patch_post.stop)

    def _callback(self, data, chat_id="123"):
        bot.handle_callback({
            "id": "cb1", "data": data,
            "message": {"chat": {"id": int(chat_id)}, "message_id": 5},
        })

    def test_product_page_has_apk_button(self):
        kb = bot.kb_vpn_buy("WireGuard VPN")
        callbacks = [b["callback_data"]
                     for row in kb["inline_keyboard"] for b in row]
        self.assertIn("vpnapk", callbacks)
        texts = [b["text"] for row in kb["inline_keyboard"] for b in row]
        self.assertIn("📱 Android — Download the app (APK)", texts)
        # trial + 4 buy buttons + back still present
        self.assertIn("vpntrial", callbacks)
        self.assertEqual(sum(1 for c in callbacks
                             if c.startswith("vpnbuy:")), 4)

    def test_product_page_download_buttons_in_order(self):
        kb = bot.kb_vpn_buy("WireGuard VPN")
        rows = kb["inline_keyboard"]
        self.assertEqual([r[0]["callback_data"] for r in rows[:4]],
                         ["vpnapk", "vpnpc", "vpnios", "vpntrial"])
        self.assertEqual([r[0]["text"] for r in rows[:3]],
                         ["📱 Android — Download the app (APK)",
                          "💻 Computer — Get WireGuard",
                          "🍎 iPhone — Get WireGuard"])
        # 4 buy plans, then Back
        self.assertEqual(sum(1 for r in rows
                             if r[0]["callback_data"].startswith("vpnbuy:")),
                         4)
        self.assertEqual(rows[-1][0]["text"], "⬅️ Back")

    def test_product_page_lead_line_names_three_platforms(self):
        ci = bot.CATS.index("VPN")
        j = bot.PRODUCTS["VPN"].index("WireGuard VPN")
        self._callback(f"p:{ci}:{j}")
        edits = self.tg.edits()
        self.assertEqual(len(edits), 1)
        text = edits[0][1]["text"]
        self.assertIn("⬇️ Download WireGuard VPN — for Android, iPhone "
                      "and computers:", text)
        self.assertIn("4 countries included: Singapore, Japan, UK, USA.",
                      text)
        self.assertIn("⚠️ Not for MPT — WireGuard is blocked on the MPT "
                      "network.", text)

    def test_payment_message_warns_mpt_not_supported(self):
        msg = bot.VPN_PAYMENT_MSG.format(plan="1 Month / 1 Device",
                                         price=7000)
        self.assertIn("⚠️ Not for MPT — WireGuard is blocked on the MPT "
                      "network.", msg)
        self.assertIn("message @biggestseller1 before paying", msg)
        self.assertIn("MPT နဲ့ အဆင်မပြေပါ", msg)

    def test_vpnpc_callback_shows_computer_message(self):
        self._callback("vpnpc")
        self.assertEqual(len(self.tg.documents()), 0)  # no APK on this path
        self.assertEqual(len(self.tg.messages()), 0)  # edit, not a new msg
        edits = self.tg.edits()
        self.assertEqual(len(edits), 1)
        text = edits[0][1]["text"]
        self.assertIn("https://www.wireguard.com/install/", text)
        for word in ("Windows", "macOS", "Linux", ".conf",
                     "free trial", "official WireGuard app"):
            self.assertIn(word, text)
        # no branded computer app is claimed
        self.assertIn("no separate WireGuard VPN app for computers", text)
        self.assertNotIn("BiggestVPN.apk", text)
        # the product-page keyboard comes back with the download buttons
        kb = edits[0][1]["reply_markup"]["inline_keyboard"]
        callbacks = [b["callback_data"] for row in kb for b in row]
        self.assertEqual(callbacks[:3], ["vpnapk", "vpnpc", "vpnios"])

    def test_vpnios_callback_shows_iphone_message(self):
        self._callback("vpnios")
        self.assertEqual(len(self.tg.documents()), 0)
        self.assertEqual(len(self.tg.messages()), 0)
        edits = self.tg.edits()
        self.assertEqual(len(edits), 1)
        text = edits[0][1]["text"]
        # official WireGuard iOS app on the App Store (verified link)
        self.assertIn("https://itunes.apple.com/us/app/wireguard/"
                      "id1441195209?ls=1&mt=8", text)
        for word in ("App Store", ".conf", "free trial",
                     "official WireGuard app"):
            self.assertIn(word, text)
        # no branded iPhone app is claimed
        self.assertIn("no separate WireGuard VPN app for iPhone", text)
        self.assertNotIn("BiggestVPN.apk", text)
        kb = edits[0][1]["reply_markup"]["inline_keyboard"]
        callbacks = [b["callback_data"] for row in kb for b in row]
        self.assertEqual(callbacks[:3], ["vpnapk", "vpnpc", "vpnios"])

    def test_vpnapk_callback_sends_apk(self):
        self._callback("vpnapk")
        docs = self.tg.documents()
        self.assertEqual(len(docs), 1)
        self.assertEqual(docs[0][2]["document"][0], "BiggestVPN.apk")
        self.assertEqual(docs[0][2]["document"][1], EXPECTED_APK_SIZE)
        self.assertEqual(len(self.tg.edits()), 1)
        self.assertIn("App sent", self.tg.edits()[0][1]["text"])

    def test_send_vpn_configs_registered(self):
        bot.send_vpn_configs("123", fake_result(app_registered=True))
        docs = self.tg.documents()
        # 4 .conf files + 1 APK
        self.assertEqual(len(docs), 5)
        names = [d[2]["document"][0] for d in docs]
        self.assertEqual(names[:4], ["BiggestVPN-Singapore.conf",
                                     "BiggestVPN-Japan.conf",
                                     "BiggestVPN-UK.conf",
                                     "BiggestVPN-USA.conf"])
        self.assertEqual(names[4], "BiggestVPN.apk")
        msgs = self.tg.messages()
        self.assertEqual(len(msgs), 1)  # welcome only, no admin warning
        text = msgs[0][1]["text"]
        self.assertIn("📱 EASIER WAY — WireGuard VPN app", text)
        self.assertIn("VPN-123456", text)
        self.assertIn("Android-only", text)
        self.assertIn("Install the free", text)  # WireGuard fallback kept
        self.assertNotIn("MPT", text)  # no claim about MPT either way

    def test_send_vpn_configs_unregistered(self):
        bot.send_vpn_configs("123", fake_result(app_registered=False))
        docs = self.tg.documents()
        self.assertEqual(len(docs), 5)  # APK still sent with the .conf files
        msgs = self.tg.messages()
        welcome = [m for m in msgs if m[1].get("chat_id") == "123"]
        self.assertEqual(len(welcome), 1)
        self.assertNotIn("EASIER WAY", welcome[0][1]["text"])
        self.assertIn("Install the free", welcome[0][1]["text"])
        admin = [m for m in msgs if m[1].get("chat_id") == "111"]
        self.assertEqual(len(admin), 1)
        self.assertIn("NOT registered with the app API",
                      admin[0][1]["text"])
        self.assertIn("VPN-123456", admin[0][1]["text"])

    def test_welcome_template_placeholders(self):
        self.assertEqual(bot.VPN_WELCOME_MSG.count("{app_section}"), 1)
        for ph in ("{plan}", "{code}", "{expires}"):
            self.assertIn(ph, bot.VPN_WELCOME_MSG)
        rendered = bot.VPN_WELCOME_MSG.format(
            plan="1 Month / 1 Device", code="VPN-123456",
            expires="2026-12-18", app_section="")
        self.assertIn("🎉 Your WireGuard VPN is ready!", rendered)
        self.assertNotIn("{app_section}", rendered)
        self.assertNotIn("EASIER WAY", rendered)

    def test_trial_delivery_includes_apk(self):
        result = fake_result(app_registered=True)
        with mock.patch.object(vpn_mod, "has_used_trial",
                               return_value=False), \
             mock.patch.object(vpn_mod, "mark_trial_used"), \
             mock.patch.object(vpn_mod, "provision",
                               return_value=(True, result)):
            self._callback("vpntrial")
        docs = self.tg.documents()
        self.assertEqual(len(docs), 5)
        self.assertEqual(docs[4][2]["document"][0], "BiggestVPN.apk")
        texts = [m[1]["text"] for m in self.tg.messages()]
        self.assertTrue(any("FREE trial is live" in t for t in texts))
        self.assertTrue(any("EASIER WAY" in t for t in texts))

    def test_paid_delivery_includes_apk(self):
        result = fake_result(app_registered=True)
        with mock.patch.object(vpn_mod, "provision",
                               return_value=(True, result)), \
             mock.patch.object(bot, "load_vpn_orders",
                               return_value={"999": {"plan": "1 Month / 1 Device"}}), \
             mock.patch.object(bot, "save_vpn_orders"):
            self._callback("vpnok:999:1 Month / 1 Device", chat_id="111")
        docs = self.tg.documents()
        self.assertEqual(len(docs), 5)
        self.assertEqual(docs[4][2]["document"][0], "BiggestVPN.apk")
        texts = [m[1]["text"] for m in self.tg.messages()]
        self.assertTrue(any("EASIER WAY" in t for t in texts))


class VpnProvisionCommandTests(unittest.TestCase):
    """Manual /vpnprovision admin command (bot.handle_message)."""

    def setUp(self):
        self.tg = TelegramRecorder()
        self.patch_post = mock.patch.object(requests, "post",
                                            side_effect=self.tg.post)
        self.patch_post.start()
        self.addCleanup(self.patch_post.stop)

    def _message(self, text, chat_id="111"):
        bot.handle_message({"message_id": 1,
                            "chat": {"id": int(chat_id)},
                            "text": text}, {})

    def _provision_result(self, app_registered=True):
        result = fake_result(app_registered=app_registered)
        result["countries"] = ["Singapore", "Japan", "UK", "USA"]
        return result

    def _admin_texts(self):
        return [m[1]["text"] for m in self.tg.messages()
                if m[1].get("chat_id") == "111"]

    def test_usage_on_wrong_arg_count(self):
        with mock.patch.object(vpn_mod, "provision") as mock_prov:
            self._message("/vpnprovision Cucumber")
            mock_prov.assert_not_called()
        self.assertTrue(any(
            "Usage: /vpnprovision <name> <plan>  (plans: 1mo, 3mo, 6mo, 1yr)"
            in t for t in self._admin_texts()))

    def test_usage_on_extra_args(self):
        with mock.patch.object(vpn_mod, "provision") as mock_prov:
            self._message("/vpnprovision John Doe 3mo")
            mock_prov.assert_not_called()
        self.assertTrue(any("Usage: /vpnprovision" in t
                            for t in self._admin_texts()))

    def test_unknown_plan_rejected(self):
        with mock.patch.object(vpn_mod, "provision") as mock_prov:
            self._message("/vpnprovision Cucumber 2mo")
            mock_prov.assert_not_called()
        self.assertTrue(any(
            "❌ Unknown plan: 2mo (use 1mo, 3mo, 6mo or 1yr)" in t
            for t in self._admin_texts()))

    def test_valid_provision_maps_plan_and_sends_configs(self):
        result = self._provision_result(app_registered=True)
        with mock.patch.object(vpn_mod, "provision",
                               return_value=(True, result)) as mock_prov:
            self._message("/vpnprovision Cucumber 3mo")
            mock_prov.assert_called_once_with(
                "Cucumber", "", "3 Months / 1 Device")
        texts = self._admin_texts()
        self.assertTrue(any("VPN-123456" in t for t in texts))
        self.assertTrue(any("2026-12-18" in t for t in texts))
        self.assertTrue(any("Singapore, Japan, UK, USA" in t
                            for t in texts))
        self.assertTrue(any("App login: registered" in t for t in texts))
        docs = self.tg.documents()
        self.assertEqual(len(docs), 5)  # 4 .conf + APK
        names = [d[2]["document"][0] for d in docs]
        self.assertEqual(names[:4], ["BiggestVPN-Singapore.conf",
                                     "BiggestVPN-Japan.conf",
                                     "BiggestVPN-UK.conf",
                                     "BiggestVPN-USA.conf"])

    def test_plan_mapping_all_labels(self):
        labels = {"1mo": "1 Month / 1 Device",
                  "3mo": "3 Months / 1 Device",
                  "6mo": "6 Months / 1 Device",
                  "1yr": "1 Year / 1 Device"}
        for short, label in labels.items():
            with mock.patch.object(vpn_mod, "provision",
                                   return_value=(True, self._provision_result())) as mock_prov:
                self._message(f"/vpnprovision Cucumber {short}")
                mock_prov.assert_called_once_with("Cucumber", "", label)

    def test_provision_failure_replies_with_error(self):
        with mock.patch.object(vpn_mod, "provision",
                               return_value=(False,
                                             "No free IPs on singapore.")):
            self._message("/vpnprovision Cucumber 3mo")
        self.assertTrue(any("❌ No free IPs on singapore." in t
                            for t in self._admin_texts()))
        self.assertEqual(len(self.tg.documents()), 0)

    def test_app_registration_failure_flagged(self):
        result = self._provision_result(app_registered=False)
        with mock.patch.object(vpn_mod, "provision",
                               return_value=(True, result)):
            self._message("/vpnprovision Cucumber 3mo")
        self.assertTrue(any(
            "⚠️ App registration failed — the code will NOT work in the "
            "WireGuard VPN app until registered" in t
            for t in self._admin_texts()))

    def test_non_admin_ignored(self):
        # A non-admin's /vpnprovision is not a command for them: the bot
        # just treats it as a normal customer message (forwarded to the
        # admin). Provision must never run. save_map is stubbed so the
        # forward does not write a real state file during the test.
        with mock.patch.object(vpn_mod, "provision") as mock_prov, \
             mock.patch.object(bot, "save_map"):
            self._message("/vpnprovision Cucumber 3mo", chat_id="999")
            mock_prov.assert_not_called()
        self.assertFalse(any("VPN-123456" in t
                             for t in self._admin_texts()))


class NewCodeCommandTests(unittest.TestCase):
    """Admin /newcode: mint an app invite code on demand (bot.handle_message)."""

    def setUp(self):
        self.tg = TelegramRecorder()
        self.patch_post = mock.patch.object(requests, "post",
                                            side_effect=self.tg.post)
        self.patch_post.start()
        self.addCleanup(self.patch_post.stop)

    def _message(self, text, chat_id="111"):
        bot.handle_message({"message_id": 1,
                            "chat": {"id": int(chat_id)},
                            "text": text}, {})

    def _admin_messages(self):
        return [m[1] for m in self.tg.messages()
                if m[1].get("chat_id") == "111"]

    def _admin_texts(self):
        return [m.get("text", "") for m in self._admin_messages()]

    def test_default_is_claude_one_month(self):
        with mock.patch.object(bot, "create_app_code",
                               return_value=(True, "TESTCODE1",
                                             "https://example.com/i/TESTCODE1")) as mk:
            self._message("/newcode")
            mk.assert_called_once_with(
                "Claude AI Pro",
                "Private Access / Unlimited Devices / 1 Month",
                "manual")
        self.assertTrue(any("TESTCODE1" in t for t in self._admin_texts()))
        self.assertTrue(any("https://example.com/i/TESTCODE1" in t
                            for t in self._admin_texts()))
        # One-tap copy button carries the code.
        self.assertTrue(any(
            "Copy code" in json.dumps(m.get("reply_markup", {}))
            and "TESTCODE1" in json.dumps(m.get("reply_markup", {}))
            for m in self._admin_messages()))

    def test_gpt_three_months(self):
        with mock.patch.object(bot, "create_app_code",
                               return_value=(True, "GPTCODE9",
                                             "https://example.com/i/GPTCODE9")) as mk:
            self._message("/newcode gpt 3mo")
            mk.assert_called_once_with(
                "Chat GPT Plus",
                "Private Access / Unlimited Devices / 3 Months",
                "manual")
        self.assertTrue(any("GPTCODE9" in t for t in self._admin_texts()))

    def test_buyer_name_labels_the_code(self):
        # Like /vpnprovision, the name comes first and is stored as
        # the code's label so the code is tracked per buyer.
        with mock.patch.object(bot, "create_app_code",
                               return_value=(True, "CUC12345",
                                             "https://example.com/i/CUC12345")) as mk:
            self._message("/newcode Cucumber")
            mk.assert_called_once_with(
                "Claude AI Pro",
                "Private Access / Unlimited Devices / 1 Month",
                "Cucumber")
        self.assertTrue(any("for Cucumber" in t
                            for t in self._admin_texts()))
        self.assertTrue(any("CUC12345" in t for t in self._admin_texts()))

    def test_name_with_product_and_plan(self):
        with mock.patch.object(bot, "create_app_code",
                               return_value=(True, "GPTCUC1",
                                             "https://example.com/i/GPTCUC1")) as mk:
            self._message("/newcode Cucumber gpt 3mo")
            mk.assert_called_once_with(
                "Chat GPT Plus",
                "Private Access / Unlimited Devices / 3 Months",
                "Cucumber")
        self.assertTrue(any("GPTCUC1" in t for t in self._admin_texts()))

    def test_unknown_product_or_plan_shows_usage(self):
        with mock.patch.object(bot, "create_app_code") as mk:
            self._message("/newcode Cucumber netflix")
            mk.assert_not_called()
        self.assertTrue(any("Usage: /newcode" in t
                            for t in self._admin_texts()))
        with mock.patch.object(bot, "create_app_code") as mk:
            self._message("/newcode claude 2mo")
            mk.assert_not_called()
        self.assertTrue(any("Usage: /newcode" in t
                            for t in self._admin_texts()))

    def test_generation_failure_reported(self):
        with mock.patch.object(bot, "create_app_code",
                               return_value=(False, "boom", None)):
            self._message("/newcode")
        self.assertTrue(any("❌ Code generation failed" in t
                            for t in self._admin_texts()))

    def test_non_admin_ignored(self):
        with mock.patch.object(bot, "create_app_code") as mk, \
             mock.patch.object(bot, "save_map"):
            self._message("/newcode", chat_id="999")
            mk.assert_not_called()
        self.assertFalse(any("TESTCODE1" in t
                             for t in self._admin_texts()))


class ApkCommandTests(unittest.TestCase):
    """Admin /apk: send the WireGuard VPN app APK to the admin chat
    (bot.handle_message)."""

    def setUp(self):
        self.tg = TelegramRecorder()
        self.patch_post = mock.patch.object(requests, "post",
                                            side_effect=self.tg.post)
        self.patch_post.start()
        self.addCleanup(self.patch_post.stop)

    def _message(self, text, chat_id="111"):
        bot.handle_message({"message_id": 1,
                            "chat": {"id": int(chat_id)},
                            "text": text}, {})

    def _admin_texts(self):
        return [m[1].get("text", "") for m in self.tg.messages()
                if m[1].get("chat_id") == "111"]

    def test_sends_apk_to_admin(self):
        self._message("/apk")
        docs = self.tg.documents()
        self.assertEqual(len(docs), 1)
        self.assertEqual(docs[0][2]["document"][0], "BiggestVPN.apk")
        self.assertEqual(docs[0][2]["document"][1], EXPECTED_APK_SIZE)
        self.assertTrue(any("forward it to your customer" in t
                            for t in self._admin_texts()))

    def test_claude_sends_claude_apk(self):
        self._message("/apk claude")
        docs = self.tg.documents()
        self.assertEqual(len(docs), 1)
        self.assertEqual(docs[0][2]["document"][0], "ClaudeAIPro.apk")
        self.assertEqual(docs[0][2]["document"][1],
                         EXPECTED_CLAUDE_APK_SIZE)
        self.assertTrue(any("forward it to your customer" in t
                            for t in self._admin_texts()))

    def test_gpt_sends_gpt_apk(self):
        self._message("/apk gpt")
        docs = self.tg.documents()
        self.assertEqual(len(docs), 1)
        self.assertEqual(docs[0][2]["document"][0], "ChatGPTPlus.apk")
        self.assertEqual(docs[0][2]["document"][1], EXPECTED_GPT_APK_SIZE)
        self.assertTrue(any("forward it to your customer" in t
                            for t in self._admin_texts()))

    def test_extra_args_shows_usage(self):
        self._message("/apk claude extra")
        self.assertEqual(self.tg.documents(), [])
        self.assertTrue(any("Usage: /apk" in t
                            for t in self._admin_texts()))

    def test_unknown_app_shows_usage(self):
        self._message("/apk netflix")
        self.assertEqual(self.tg.documents(), [])
        self.assertTrue(any("Usage: /apk" in t
                            for t in self._admin_texts()))

    def test_missing_apk_reported(self):
        with mock.patch.object(bot, "send_apk", return_value=False):
            self._message("/apk")
        self.assertEqual(self.tg.documents(), [])
        self.assertTrue(any("Could not send the APK" in t
                            for t in self._admin_texts()))

    def test_non_admin_ignored(self):
        self._message("/apk", chat_id="999")
        self.assertEqual(self.tg.documents(), [])
        self.assertFalse(any("forward it to your customer" in t
                             for t in self._admin_texts()))


class ManualVpnDeliveryTests(unittest.TestCase):
    """One-tap WireGuard VPN delivery for no-order receipts.

    Admin taps 📦 Deliver on a receipt with no pending order, picks a
    plan button, and the bot provisions + delivers exactly like the
    approved-order (vpnok:) path. The typed flow stays intact via the
    "Other product" button.
    """

    def setUp(self):
        self.tg = TelegramRecorder()
        self.patch_post = mock.patch.object(requests, "post",
                                            side_effect=self.tg.post)
        self.patch_post.start()
        self.addCleanup(self.patch_post.stop)
        # In-memory delivery_pending.json so no real state file is touched.
        self.delivery = {}
        self.p_load = mock.patch.object(
            bot, "load_delivery", side_effect=lambda: dict(self.delivery))
        self.p_save = mock.patch.object(
            bot, "save_delivery",
            side_effect=lambda d: (self.delivery.clear(),
                                   self.delivery.update(d)))
        self.p_load.start()
        self.p_save.start()
        self.addCleanup(self.p_load.stop)
        self.addCleanup(self.p_save.stop)

    def _callback(self, data, chat_id="111"):
        bot.handle_callback({
            "id": "cb1", "data": data,
            "message": {"chat": {"id": int(chat_id)}, "message_id": 5},
        })

    def _message(self, text, chat_id="111"):
        bot.handle_message({"message_id": 1,
                            "chat": {"id": int(chat_id)},
                            "text": text}, {})

    def _texts(self, chat_id):
        return [m[1]["text"] for m in self.tg.messages()
                if m[1].get("chat_id") == chat_id]

    def test_deliver_offers_vpn_plan_buttons(self):
        self._callback("deliver:1697785321")
        self.assertEqual(self.delivery,
                         {"111": {"customer": "1697785321",
                                  "step": "product"}})
        msgs = [m for m in self.tg.messages()
                if m[1].get("chat_id") == "111"]
        self.assertEqual(len(msgs), 1)
        kb = msgs[0][1]["reply_markup"]["inline_keyboard"]
        callbacks = [b["callback_data"] for row in kb for b in row]
        self.assertEqual(callbacks, [
            "delvpn:1697785321:1mo", "delvpn:1697785321:3mo",
            "delvpn:1697785321:6mo", "delvpn:1697785321:1yr",
            "delother:1697785321"])
        texts = [b["text"] for row in kb for b in row]
        self.assertEqual(texts, [
            "🛡️ 1 Month / 1 Device — 7,000 Ks",
            "🛡️ 3 Months / 1 Device — 17,000 Ks",
            "🛡️ 6 Months / 1 Device — 30,000 Ks",
            "🛡️ 1 Year / 1 Device — 50,000 Ks",
            "📝 Other product — type the name"])
        self.assertIn("Tap a WireGuard VPN plan",
                      msgs[0][1]["text"])

    def test_callback_data_within_64_bytes(self):
        kb = bot.kb_deliver_vpn("1697785321")
        for row in kb["inline_keyboard"]:
            for b in row:
                self.assertLessEqual(
                    len(b["callback_data"].encode()), 64,
                    b["callback_data"])

    def test_delother_falls_back_to_typed_flow(self):
        self._callback("deliver:1697785321")
        self._callback("delother:1697785321")
        self.assertTrue(any("Type the product name" in t
                            for t in self._texts("111")))
        # Entry still at step "product": typing a name goes through the
        # existing typed flow unchanged.
        self.assertEqual(self.delivery["111"]["step"], "product")
        self._message("Udemy Courses")
        self.assertTrue(any("Product: Udemy Courses" in t
                            for t in self._texts("111")))
        self.assertEqual(self.delivery["111"]["step"], "details")
        self._message("Login: user@example.com / pass123")
        self.assertTrue(any("🎉 Your Udemy Courses is ready!" in t
                            for t in self._texts("1697785321")))
        self.assertTrue(any("✅ Udemy Courses delivered to 1697785321." in t
                            for t in self._texts("111")))
        self.assertEqual(self.delivery, {})

    def test_delvpn_provisions_and_delivers(self):
        result = fake_result(app_registered=True)
        result["countries"] = ["Singapore", "Japan", "UK", "USA"]
        self.delivery["111"] = {"customer": "1697785321",
                                "step": "product"}
        with mock.patch.object(vpn_mod, "provision",
                               return_value=(True, result)) as mock_prov:
            self._callback("delvpn:1697785321:3mo")
            mock_prov.assert_called_once_with(
                "1697785321", "1697785321", "3 Months / 1 Device")
        # Customer: "setting up" notice, then 4 .conf + APK + welcome.
        self.assertTrue(any("Setting up your VPN" in t
                            for t in self._texts("1697785321")))
        docs = self.tg.documents()
        self.assertEqual(len(docs), 5)
        self.assertEqual(docs[4][2]["document"][0], "BiggestVPN.apk")
        self.assertTrue(any("EASIER WAY" in t
                            for t in self._texts("1697785321")))
        # Admin: delivery confirmed with code + plan; entry cleared.
        self.assertTrue(any(
            "✅ VPN delivered to 1697785321 (3 Months / 1 Device, "
            "code VPN-123456)." in t for t in self._texts("111")))
        self.assertEqual(self.delivery, {})

    def test_delvpn_all_plan_buttons_map(self):
        labels = {"1mo": "1 Month / 1 Device",
                  "3mo": "3 Months / 1 Device",
                  "6mo": "6 Months / 1 Device",
                  "1yr": "1 Year / 1 Device"}
        for short, label in labels.items():
            self.delivery["111"] = {"customer": "1697785321",
                                    "step": "product"}
            with mock.patch.object(
                    vpn_mod, "provision",
                    return_value=(True, fake_result())) as mock_prov:
                self._callback(f"delvpn:1697785321:{short}")
                mock_prov.assert_called_once_with(
                    "1697785321", "1697785321", label)
            self.assertEqual(self.delivery, {})

    def test_delvpn_failure_keeps_receipt_pending(self):
        self.delivery["111"] = {"customer": "1697785321",
                                "step": "product"}
        with mock.patch.object(vpn_mod, "provision",
                               return_value=(False,
                                             "No free IPs on singapore.")):
            self._callback("delvpn:1697785321:3mo")
        self.assertTrue(any(
            "❌ VPN provisioning failed for 1697785321: "
            "No free IPs on singapore." in t
            for t in self._texts("111")))
        self.assertEqual(len(self.tg.documents()), 0)
        self.assertFalse(any("Your WireGuard VPN is ready" in t
                             for t in self._texts("1697785321")))
        # Nothing marked delivered: the entry stays for a retry.
        self.assertEqual(self.delivery,
                         {"111": {"customer": "1697785321",
                                  "step": "product"}})

    def test_delvpn_without_pending_delivery_refused(self):
        with mock.patch.object(vpn_mod, "provision") as mock_prov:
            self._callback("delvpn:1697785321:3mo")
            mock_prov.assert_not_called()
        self.assertTrue(any("❌ No pending delivery for 1697785321." in t
                            for t in self._texts("111")))
        self.assertEqual(len(self.tg.documents()), 0)

    def test_delvpn_non_admin_ignored(self):
        self.delivery["111"] = {"customer": "1697785321",
                                "step": "product"}
        with mock.patch.object(vpn_mod, "provision") as mock_prov:
            self._callback("delvpn:1697785321:3mo", chat_id="999")
            mock_prov.assert_not_called()
        self.assertEqual(len(self.tg.documents()), 0)


class VpnApiRegistrationTests(unittest.TestCase):
    """provision()/renew()/revoke() talk to the vpn-api (stubbed HTTP).

    The node agent is stubbed too (_agent_get/_agent_post): no live
    calls. The three pending nodes get TEST-NET hosts here so the
    four-node path is exercised; the skip-when-host-is-None path is
    covered separately in FourNodeTests.
    """

    def setUp(self):
        self.store = {}
        self.api_calls = []
        self.agent_posts = []
        vpn_mod.VPN_API_ADMIN_SECRET = "dummy-admin-secret-for-tests"
        self.p_load = mock.patch.object(vpn_mod, "_load",
                                        side_effect=lambda: dict(self.store))
        # _save replaces the whole store; emulate with a plain dict copy.
        self.p_save = mock.patch.object(
            vpn_mod, "_save",
            side_effect=lambda d: (self.store.clear(), self.store.update(d)))
        self.p_load.start()
        self.p_save.start()
        self.addCleanup(self.p_load.stop)
        self.addCleanup(self.p_save.stop)
        # Pending nodes get fake hosts so provision() reaches the
        # stubbed agent for all four; restored after each test.
        self._orig_hosts = {k: v.get("host")
                            for k, v in vpn_mod.SERVERS.items()}
        for node_id, host in (("japan", "203.0.113.2"),
                              ("uk", "203.0.113.3"),
                              ("usa", "203.0.113.4")):
            vpn_mod.SERVERS[node_id]["host"] = host
        self.addCleanup(self._restore_hosts)
        self.p_get = mock.patch.object(vpn_mod, "_agent_get",
                                       side_effect=self._fake_agent_get)
        self.p_post = mock.patch.object(vpn_mod, "_agent_post",
                                        side_effect=self._fake_agent_post)
        self.p_get.start()
        self.p_post.start()
        self.addCleanup(self.p_get.stop)
        self.addCleanup(self.p_post.stop)
        self.p_urlopen = mock.patch("urllib.request.urlopen",
                                    side_effect=self._fake_urlopen)
        self.p_urlopen.start()
        self.addCleanup(self.p_urlopen.stop)

    def _restore_hosts(self):
        for node_id, host in self._orig_hosts.items():
            vpn_mod.SERVERS[node_id]["host"] = host

    @staticmethod
    def _fake_agent_get(node_id, path, timeout=10):
        if path == "/health":
            return True, {"server_public_key": "c2VydmVycHVi",
                          "active_peers": 0}, 200
        return False, "unexpected path", 404

    def _fake_agent_post(self, node_id, path, payload, timeout=10):
        self.agent_posts.append((node_id, path, payload))
        return True, {"status": "connected"}, 200

    def _fake_urlopen(self, req, timeout=None):
        payload = json.loads(req.data.decode())
        self.api_calls.append((req.full_url, payload))
        body = json.dumps({"ok": True}).encode()
        resp = mock.MagicMock()
        resp.read.return_value = body
        resp.__enter__.return_value = resp
        resp.__exit__.return_value = False
        return resp

    def test_provision_registers_code_with_api(self):
        ok, result = vpn_mod.provision("Test User", 123,
                                       "1 Month / 1 Device")
        self.assertTrue(ok)
        self.assertTrue(result["app_registered"])
        self.assertEqual(len(self.api_calls), 1)
        url, payload = self.api_calls[0]
        self.assertTrue(url.endswith("/api/admin/register"))
        self.assertEqual(payload["code"], result["code"])
        self.assertEqual(set(payload["configs"]), {
            "singapore", "japan", "uk", "usa"})
        self.assertEqual(payload["trial"], False)
        # every node got a peer-add, each in its own subnet
        added = [(n, p) for n, path, p in self.agent_posts
                 if path == "/peers/add"]
        self.assertEqual({n for n, _ in added},
                         {"singapore", "japan", "uk", "usa"})
        for node_id, payload in added:
            subnet = vpn_mod.SERVERS[node_id]["subnet"]
            self.assertTrue(payload["assigned_ip"].startswith(subnet + "."))
        self.assertEqual(result["countries"],
                         ["Singapore", "Japan", "UK", "USA"])

    def test_provision_still_succeeds_when_api_down(self):
        with mock.patch("urllib.request.urlopen",
                        side_effect=Exception("no route")):
            ok, result = vpn_mod.provision("Test User", 123,
                                           "1 Month / 1 Device")
        self.assertTrue(ok)  # .conf delivery must not break
        self.assertFalse(result["app_registered"])

    def test_renew_and_revoke_mirror_to_api(self):
        ok, result = vpn_mod.provision("Test User", 123,
                                       "1 Month / 1 Device")
        self.assertTrue(ok)
        code = result["code"]
        self.api_calls.clear()
        ok, _ = vpn_mod.renew(code, 30)
        self.assertTrue(ok)
        self.assertTrue(any(u.endswith("/api/admin/renew")
                            for u, _ in self.api_calls))
        self.api_calls.clear()
        ok, _ = vpn_mod.revoke(code)
        self.assertTrue(ok)
        self.assertTrue(any(u.endswith("/api/admin/revoke")
                            for u, _ in self.api_calls))


class FourNodeTests(unittest.TestCase):
    """Phase 2: four nodes in SERVERS, pending nodes skipped cleanly.

    Agent + vpn-api HTTP are stubbed; no live calls. The default
    SERVERS (Japan/UK/USA host=None) is used as-is unless a test
    injects fake TEST-NET hosts for the pending nodes.
    """

    def setUp(self):
        self.store = {}
        self.api_calls = []
        self.agent_gets = []
        self.agent_posts = []
        self.health_peers = 0
        vpn_mod.VPN_API_ADMIN_SECRET = "dummy-admin-secret-for-tests"
        self.p_load = mock.patch.object(vpn_mod, "_load",
                                        side_effect=lambda: dict(self.store))
        self.p_save = mock.patch.object(
            vpn_mod, "_save",
            side_effect=lambda d: (self.store.clear(), self.store.update(d)))
        self.p_load.start()
        self.p_save.start()
        self.addCleanup(self.p_load.stop)
        self.addCleanup(self.p_save.stop)
        self.p_get = mock.patch.object(vpn_mod, "_agent_get",
                                       side_effect=self._fake_agent_get)
        self.p_post = mock.patch.object(vpn_mod, "_agent_post",
                                        side_effect=self._fake_agent_post)
        self.p_get.start()
        self.p_post.start()
        self.addCleanup(self.p_get.stop)
        self.addCleanup(self.p_post.stop)
        self.p_urlopen = mock.patch("urllib.request.urlopen",
                                    side_effect=self._fake_urlopen)
        self.p_urlopen.start()
        self.addCleanup(self.p_urlopen.stop)

    def _fake_agent_get(self, node_id, path, timeout=10):
        self.agent_gets.append((node_id, path))
        if path == "/health":
            return True, {"server_public_key": "c2VydmVycHVi",
                          "active_peers": self.health_peers}, 200
        return False, "unexpected path", 404

    def _fake_agent_post(self, node_id, path, payload, timeout=10):
        self.agent_posts.append((node_id, path, payload))
        return True, {"status": "connected"}, 200

    def _fake_urlopen(self, req, timeout=None):
        payload = json.loads(req.data.decode())
        self.api_calls.append((req.full_url, payload))
        body = json.dumps({"ok": True}).encode()
        resp = mock.MagicMock()
        resp.read.return_value = body
        resp.__enter__.return_value = resp
        resp.__exit__.return_value = False
        return resp

    def _give_pending_nodes_hosts(self):
        orig = {k: v.get("host") for k, v in vpn_mod.SERVERS.items()}
        for node_id, host in (("japan", "203.0.113.2"),
                              ("uk", "203.0.113.3"),
                              ("usa", "203.0.113.4")):
            vpn_mod.SERVERS[node_id]["host"] = host
        self.addCleanup(lambda: [vpn_mod.SERVERS[k].__setitem__("host", v)
                                 for k, v in orig.items()])

    def _clear_pending_nodes_hosts(self):
        # All four nodes are live now; a test that needs the old
        # "pending node" state clears the hosts and restores them.
        orig = {k: v.get("host") for k, v in vpn_mod.SERVERS.items()}
        for node_id in ("japan", "uk", "usa"):
            vpn_mod.SERVERS[node_id]["host"] = None
        self.addCleanup(lambda: [vpn_mod.SERVERS[k].__setitem__("host", v)
                                 for k, v in orig.items()])

    def test_servers_has_four_nodes(self):
        self.assertEqual(set(vpn_mod.SERVERS),
                         {"singapore", "japan", "uk", "usa"})
        sg = vpn_mod.SERVERS["singapore"]
        self.assertEqual(sg["host"], "34.143.232.211")
        self.assertEqual(sg["subnet"], "10.66.66")
        self.assertEqual(sg["server_ip"], "10.66.66.1")
        self.assertEqual(sg["cert"], "certs/sg-cert.pem")
        for node_id, host, subnet, server_ip, cert in (
                ("japan", "34.146.164.146", "10.67.66", "10.67.66.1", "certs/jp-cert.pem"),
                ("uk", "34.39.96.141", "10.68.66", "10.68.66.1", "certs/uk-cert.pem"),
                ("usa", "35.224.177.1", "10.69.66", "10.69.66.1", "certs/us-cert.pem")):
            node = vpn_mod.SERVERS[node_id]
            self.assertEqual(node["host"], host, node_id)
            self.assertEqual(node["subnet"], subnet)
            self.assertEqual(node["server_ip"], server_ip)
            self.assertEqual(node["cert"], cert)
        # subnets and gateway IPs are distinct per node
        self.assertEqual(len({v["subnet"] for v in vpn_mod.SERVERS.values()}), 4)
        self.assertEqual(len({v["server_ip"] for v in vpn_mod.SERVERS.values()}), 4)

    def test_provision_skips_pending_nodes_cleanly(self):
        self._clear_pending_nodes_hosts()
        ok, result = vpn_mod.provision("Test User", 123,
                                       "1 Month / 1 Device")
        self.assertTrue(ok, result)
        self.assertEqual(set(result["configs"]), {"singapore"})
        self.assertEqual(result["countries"], ["Singapore"])
        self.assertTrue(result["app_registered"])
        # the agent was only ever contacted for Singapore
        self.assertEqual({n for n, _ in self.agent_gets}, {"singapore"})
        self.assertEqual({n for n, _, _ in self.agent_posts}, {"singapore"})
        stored = self.store[result["code"]]
        self.assertEqual(stored["ips"], {"singapore": "10.66.66.2"})

    def test_provision_four_nodes_with_fake_hosts(self):
        self._give_pending_nodes_hosts()
        ok, result = vpn_mod.provision("Test User", 123,
                                       "1 Month / 1 Device")
        self.assertTrue(ok, result)
        self.assertEqual(set(result["configs"]),
                         {"singapore", "japan", "uk", "usa"})
        self.assertEqual(result["countries"],
                         ["Singapore", "Japan", "UK", "USA"])
        for node_id, host, server_ip in (
                ("singapore", "34.143.232.211", "10.66.66.1"),
                ("japan", "203.0.113.2", "10.67.66.1"),
                ("uk", "203.0.113.3", "10.68.66.1"),
                ("usa", "203.0.113.4", "10.69.66.1")):
            conf = result["configs"][node_id]
            self.assertIn(f"DNS = {server_ip}", conf)
            self.assertIn(f"Endpoint = {host}:51820", conf)
            self.assertIn("MTU = 1420", conf)
            self.assertIn("PersistentKeepalive = 25", conf)
        ips = self.store[result["code"]]["ips"]
        self.assertEqual(ips, {"singapore": "10.66.66.2",
                               "japan": "10.67.66.2",
                               "uk": "10.68.66.2",
                               "usa": "10.69.66.2"})

    def test_ip_pools_are_per_node_and_independent(self):
        # one existing customer already holds .2 on SG and JP
        vpn_mod._save({"VPN-000001": {
            "name": "Existing", "telegram_id": "1",
            "plan": "1 Month / 1 Device", "active": True,
            "ips": {"singapore": "10.66.66.2", "japan": "10.67.66.2"},
            "client_pub": "dGVzdA=="}})
        self.assertEqual(vpn_mod._next_ip("singapore"), "10.66.66.3")
        self.assertEqual(vpn_mod._next_ip("japan"), "10.67.66.3")
        # UK/USA pools are untouched by the SG/JP allocations
        self.assertEqual(vpn_mod._next_ip("uk"), "10.68.66.2")
        self.assertEqual(vpn_mod._next_ip("usa"), "10.69.66.2")
        for node_id in vpn_mod.SERVERS:
            ip = vpn_mod._next_ip(node_id)
            last = int(ip.rsplit(".", 1)[-1])
            self.assertGreaterEqual(last, 2)
            self.assertLessEqual(last, 127)

    def test_resync_skips_pending_nodes(self):
        self._clear_pending_nodes_hosts()
        vpn_mod._save({"VPN-000001": {
            "name": "Existing", "telegram_id": "1",
            "plan": "1 Month / 1 Device", "active": True,
            "ips": {"singapore": "10.66.66.2"},
            "client_pub": "dGVzdA=="}})
        self.health_peers = 0
        result = vpn_mod.resync_peers()
        self.assertEqual(set(result),
                         {"singapore", "japan", "uk", "usa"})
        for node_id in ("japan", "uk", "usa"):
            self.assertEqual(result[node_id], {"readded": 0, "errors": []})
        self.assertEqual(result["singapore"]["readded"], 1)
        self.assertEqual(result["singapore"]["errors"], [])
        self.assertEqual({n for n, _ in self.agent_gets}, {"singapore"})
        self.assertEqual([(n, p) for n, p, _ in self.agent_posts],
                         [("singapore", "/peers/add")])

    def test_resync_no_readd_when_peers_present(self):
        vpn_mod._save({"VPN-000001": {
            "name": "Existing", "telegram_id": "1",
            "plan": "1 Month / 1 Device", "active": True,
            "ips": {"singapore": "10.66.66.2"},
            "client_pub": "dGVzdA=="}})
        self.health_peers = 3
        result = vpn_mod.resync_peers()
        self.assertEqual(result["singapore"], {"readded": 0, "errors": []})
        self.assertEqual(self.agent_posts, [])

    def test_revoke_skips_pending_nodes(self):
        self._give_pending_nodes_hosts()
        ok, result = vpn_mod.provision("Test User", 123,
                                       "1 Month / 1 Device")
        self.assertTrue(ok, result)
        code = result["code"]
        self.agent_posts.clear()
        # drop the UK/USA hosts again: revoke must still succeed and
        # only touch the nodes that are live now
        vpn_mod.SERVERS["uk"]["host"] = None
        vpn_mod.SERVERS["usa"]["host"] = None
        ok, errors = vpn_mod.revoke(code)
        self.assertTrue(ok)
        self.assertEqual(errors, [])
        self.assertEqual({n for n, _, _ in self.agent_posts},
                         {"singapore", "japan"})
        self.assertNotIn(code, self.store)


class VpnApiEndpointTests(unittest.TestCase):
    """Real Flask app: register a bot-issued code, then log in with it."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="vpn-api-test-")
        os.environ["DATA_DIR"] = cls.tmp
        os.environ["ADMIN_SECRET"] = "dummy-admin-secret-for-tests"
        spec = importlib.util.spec_from_file_location(
            "vpn_api_app", os.path.join(HERE, "..", "vpn-api", "app.py"))
        cls.mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.mod)
        cls.client = cls.mod.app.test_client()

    def test_register_then_login_round_trip(self):
        code = "VPN-123456"
        configs = {"singapore": "[Interface]\nPrivateKey = dGVzdA==\n",
                   "japan": "[Interface]\nPrivateKey = dGVzdA==\n",
                   "uk": "[Interface]\nPrivateKey = dGVzdA==\n",
                   "usa": "[Interface]\nPrivateKey = dGVzdA==\n"}
        r = self.client.post("/api/admin/register", json={
            "admin_secret": "dummy-admin-secret-for-tests",
            "code": code, "name": "Test User", "telegram_id": 123,
            "expires_at": "2026-12-18T00:00:00+00:00",
            "configs": configs, "client_pub": "dGVzdA==",
            "trial": False})
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.get_json()["ok"])

        r = self.client.post("/api/login",
                             json={"code": code, "device_id": "dev1"})
        self.assertEqual(r.status_code, 200)
        data = r.get_json()
        self.assertTrue(data["ok"])
        self.assertEqual(data["configs"], configs)
        self.assertGreater(data["days_left"], 0)
        # all four nodes are live now, so all four appear in the
        # servers map — a pending node (no host yet) must NOT appear,
        # or the app would show dead toggles for it
        self.assertEqual(data["servers"], {"singapore": "Singapore",
                                           "japan": "Japan",
                                           "uk": "UK",
                                           "usa": "USA"})
        self.assertEqual(data["ss_configs"], {})

        # unknown code is refused
        r = self.client.post("/api/login",
                             json={"code": "VPN-999999", "device_id": "dev1"})
        self.assertEqual(r.status_code, 401)

        # renew extends the expiry the app sees
        r = self.client.post("/api/admin/renew", json={
            "admin_secret": "dummy-admin-secret-for-tests",
            "code": code, "days": 30})
        self.assertEqual(r.status_code, 200)

        # revoke removes the record: login fails again
        r = self.client.post("/api/admin/revoke", json={
            "admin_secret": "dummy-admin-secret-for-tests", "code": code})
        self.assertEqual(r.status_code, 200)
        r = self.client.post("/api/login",
                             json={"code": code, "device_id": "dev1"})
        self.assertEqual(r.status_code, 401)

    def test_register_requires_admin_secret(self):
        r = self.client.post("/api/admin/register", json={
            "admin_secret": "wrong", "code": "VPN-000000",
            "configs": {"singapore": "x"},
            "expires_at": "2026-12-18T00:00:00+00:00"})
        self.assertEqual(r.status_code, 403)
        r = self.client.post("/api/admin/register", json={
            "admin_secret": "dummy-admin-secret-for-tests",
            "code": "VPN-000001", "configs": {},
            "expires_at": "2026-12-18T00:00:00+00:00"})
        self.assertEqual(r.status_code, 400)


class ApkFileTests(unittest.TestCase):
    def test_shipped_apk_is_verified_v3(self):
        path = os.path.join(HERE, "biggest-vpn.apk")
        self.assertTrue(os.path.exists(path), "biggest-vpn.apk missing")
        h = hashlib.sha256()
        size = 0
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
                size += len(chunk)
        self.assertEqual(size, EXPECTED_APK_SIZE)
        self.assertEqual(h.hexdigest(), EXPECTED_APK_SHA256)

    def test_no_secrets_in_changed_files(self):
        for name in ("bot.py", "vpn.py"):
            with open(os.path.join(HERE, name), encoding="utf-8") as f:
                text = f.read()
            self.assertNotIn("PRIVATE KEY", text)
            self.assertNotIn("dummy-admin-secret-for-tests", text)
        with open(os.path.join(HERE, "..", "vpn-api", "app.py"),
                  encoding="utf-8") as f:
            api_text = f.read()
        self.assertNotIn("dummy-admin-secret-for-tests", api_text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
