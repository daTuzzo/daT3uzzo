import copy
import unittest
from unittest.mock import patch

from dat3uzzo import phone


class Routing(unittest.TestCase):
    def setUp(self):
        self.before = {"TCP": {"443": {"HTTPS": True}, "8317": {}}, "Web": {
            "example:443": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:3773"}}},
            "example:10000": {"Handlers": {"/": {"Proxy": "http://127.0.0.1:8787"}}}}}
        self.after = copy.deepcopy(self.before)
        phone.handlers(self.after)[phone.PATH] = phone.TARGET

    def test_only_exact_path_can_change(self):
        for on, start, end in [(True, self.before, self.after), (False, self.after, self.before)]:
            with patch.object(phone, "_serve", side_effect=[start, None, end]) as serve:
                phone.route(on)
                self.assertEqual(serve.call_args_list[1].args,
                                 ("--bg", "--https=443", "--set-path=" + phone.PATH,
                                  phone.TARGET["Proxy"] if on else "off"))
                self.assertEqual(serve.call_count, 3)
            with patch.object(phone, "_serve", return_value=end) as serve:
                phone.route(on)
                serve.assert_called_once_with("status", "--json")

    def test_refuse_conflicts_and_public_serve(self):
        for key in ["/", "/api", phone.PATH]:
            state = copy.deepcopy(self.before)
            phone.handlers(state)[key] = {"Proxy": "http://127.0.0.1:1337"}
            with self.assertRaises(ValueError):
                phone.check(state, True)
            if key == phone.PATH:
                with self.assertRaises(ValueError):
                    phone.check(state, False)
        with self.assertRaises(ValueError):
            phone.check(dict(self.before, AllowFunnel={"example:443": True}), True)

    def test_unexpected_changes_roll_back_only_our_route(self):
        with patch.object(phone, "_serve", side_effect=[self.before, None, dict(self.after, new=True), None]) as serve:
            with self.assertRaises(ValueError):
                phone.route(True)
            self.assertEqual(serve.call_args.args, ("--bg", "--https=443", "--set-path=" + phone.PATH, "off"))

    def test_chat_can_be_added_and_removed_without_touching_transcription(self):
        both = copy.deepcopy(self.after)
        phone.handlers(both)[phone.CHAT] = phone.CHAT_TARGET
        for on, start, end in [(True, self.after, both), (False, both, self.after)]:
            with patch.object(phone, "_serve", side_effect=[start, None, end]) as serve:
                phone.route(on, phone.CHAT)
                self.assertEqual(serve.call_args_list[1].args,
                                 ("--bg", "--https=443", "--set-path=/ws",
                                  phone.BASE + "/ws" if on else "off"))
                self.assertEqual(serve.call_count, 3)
        with patch.object(phone, "_serve", side_effect=[self.after, None, dict(both, extra=True), None]) as serve:
            with self.assertRaises(ValueError):
                phone.route(True, phone.CHAT)
            self.assertEqual(serve.call_args.args, ("--bg", "--https=443", "--set-path=/ws", "off"))
        with patch.object(phone, "configured", return_value=True), patch.object(phone, "_serve", return_value=both), \
                patch.object(phone, "route") as route, patch.object(phone.ui, "set_mod"):
            phone.disable()
            self.assertEqual([c.args for c in route.call_args_list], [(False, "/ws"), (False,)])

    def test_never_take_over_an_existing_chat_service(self):
        for key in ["/ws", "/ws/"]:
            state = copy.deepcopy(self.after)
            phone.handlers(state)[key] = {"Proxy": "http://127.0.0.1:1337"}
            with self.assertRaises(ValueError):
                phone.check(state, True, phone.CHAT)
        with self.assertRaises(ValueError):
            phone.check(self.before, True, "/")

    def test_history_is_separate_and_only_our_private_route_is_removed(self):
        base = copy.deepcopy(self.after)
        phone.handlers(base)[phone.CHAT] = phone.CHAT_TARGET
        after = copy.deepcopy(base)
        phone.handlers(after)[phone.HISTORY] = phone.HISTORY_TARGET
        with patch.object(phone, "_serve", side_effect=[base, None, after]) as serve:
            phone.route(True, phone.HISTORY)
            self.assertEqual(serve.call_args_list[1].args,
                             ("--bg", "--https=443", "--set-path=" + phone.HISTORY,
                              phone.HISTORY_TARGET["Proxy"]))
        with patch.object(phone, "configured", return_value=True), patch.object(phone, "_serve", return_value=after), \
                patch.object(phone, "route") as route, patch.object(phone.ui, "set_mod"):
            phone.disable()
            self.assertEqual([c.args for c in route.call_args_list],
                             [(False, phone.HISTORY), (False, phone.CHAT), (False,)])
        phone.handlers(base)[phone.HISTORY + "other"] = {"Proxy": "http://127.0.0.1:1337"}
        with self.assertRaises(ValueError):
            phone.check(base, True, phone.HISTORY)
