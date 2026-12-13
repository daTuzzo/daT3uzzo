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
