import os
import stat
import tempfile
import unittest

from walkie_gateway import security

from .keys import KEY, PhoneKey


class Clock:
    now = 100.0

    def __call__(self):
        return self.now


class BindTest(unittest.TestCase):
    def test_only_the_tailnet_and_loopback_may_be_bound(self):
        self.assertEqual(security.check_bind("100.100.1.1"), "100.100.1.1")
        self.assertEqual(security.check_bind("127.0.0.1"), "127.0.0.1")
        for address in ("0.0.0.0", "::", "192.168.1.5", "8.8.8.8", "100.128.0.1", "100.63.255.255", "not an address", ""):
            with self.assertRaises(security.SecurityError, msg=address):
                security.check_bind(address)

    def test_tailnet_range(self):
        self.assertTrue(security.is_tailnet("100.64.0.0"))
        self.assertTrue(security.is_tailnet("100.127.255.255"))
        self.assertTrue(security.is_tailnet("::ffff:100.100.1.1"))
        self.assertFalse(security.is_tailnet("100.128.0.0"))
        self.assertFalse(security.is_tailnet("10.0.0.1"))
        self.assertFalse(security.is_tailnet("fe80::1"))


class SealTest(unittest.TestCase):
    """One connection's encryption: what opens, and what doesn't."""

    TOKEN = "ab" * 32

    def pair(self, token=TOKEN, server_nonce="1" * 32, client_nonce="2" * 32):
        key = security.frame_key(token, server_nonce, client_nonce)
        return security.Seal(key, security.PHONE_TO_GATEWAY), security.Seal(key, security.GATEWAY_TO_PHONE)

    def test_the_key_comes_from_the_token_and_both_nonces_and_gives_no_proof_away(self):
        key = security.frame_key(self.TOKEN, "1" * 32, "2" * 32)
        self.assertEqual(len(key), 32)
        self.assertEqual(key, security.frame_key(self.TOKEN, "1" * 32, "2" * 32))
        self.assertNotEqual(key, security.frame_key("cd" * 32, "1" * 32, "2" * 32))
        self.assertNotEqual(key, security.frame_key(self.TOKEN, "3" * 32, "2" * 32))
        self.assertNotEqual(key, security.frame_key(self.TOKEN, "1" * 32, "3" * 32))
        for proof in (security.phone_mac(self.TOKEN, "1" * 32, "2" * 32), security.gateway_mac(self.TOKEN, "1" * 32, "2" * 32)):
            self.assertNotEqual(key, bytes.fromhex(proof))

    def test_a_round_trip_each_way(self):
        phone, gateway = self.pair()
        for text in (b"", b"one", b"two", bytes(range(256)) * 60):
            self.assertEqual(gateway.open(phone.seal(text)), text)
            self.assertEqual(phone.open(gateway.seal(text)), text)

    def test_the_wire_hides_the_words(self):
        phone, _ = self.pair()
        data = phone.seal(b"a few spoken words")
        self.assertNotIn(b"spoken", data)
        self.assertEqual(len(data), len(b"a few spoken words") + security.Seal.TAG_BYTES)
        self.assertNotEqual(phone.seal(b"again"), phone.seal(b"again"))  # no two frames alike

    def test_a_changed_byte_fails_to_open(self):
        phone, gateway = self.pair()
        data = bytearray(phone.seal(b"hello"))
        for i in (0, len(data) // 2, len(data) - 1):
            changed = bytearray(data)
            changed[i] ^= 0x40
            with self.assertRaises(security.SecurityError):
                self.pair()[1].open(bytes(changed))
        self.assertEqual(gateway.open(bytes(data)), b"hello")

    def test_a_replayed_frame_fails_to_open(self):
        phone, gateway = self.pair()
        data = phone.seal(b"once")
        self.assertEqual(gateway.open(data), b"once")
        with self.assertRaises(security.SecurityError):
            gateway.open(data)

    def test_frames_out_of_order_fail_to_open(self):
        phone, gateway = self.pair()
        first, second = phone.seal(b"first"), phone.seal(b"second")
        with self.assertRaises(security.SecurityError):
            gateway.open(second)
        fresh = self.pair()[1]
        self.assertEqual(fresh.open(first), b"first")
        self.assertEqual(fresh.open(second), b"second")

    def test_a_skipped_frame_fails_to_open(self):
        phone, gateway = self.pair()
        phone.seal(b"lost on the way")
        with self.assertRaises(security.SecurityError):
            gateway.open(phone.seal(b"next"))

    def test_the_wrong_key_fails_to_open(self):
        phone, _ = self.pair()
        data = phone.seal(b"hello")
        for other in (self.pair(token="cd" * 32), self.pair(server_nonce="9" * 32), self.pair(client_nonce="9" * 32)):
            with self.assertRaises(security.SecurityError):
                other[1].open(data)

    def test_a_frame_opens_only_in_its_own_direction(self):
        phone, gateway = self.pair()
        with self.assertRaises(security.SecurityError):
            phone.open(phone.seal(b"to the gateway"))
        with self.assertRaises(security.SecurityError):
            gateway.open(gateway.seal(b"to the phone"))

    def test_a_failure_does_not_unlock_the_next_frame(self):
        phone, gateway = self.pair()
        good = phone.seal(b"good")
        with self.assertRaises(security.SecurityError):
            gateway.open(b"\0" * 20)
        with self.assertRaises(security.SecurityError):
            gateway.open(good)  # the count moved on: the connection is over


class PairingWindowTest(unittest.TestCase):
    SERVER, CLIENT = "1" * 32, "2" * 32

    def attempt(self, window, code):
        mac = security.pair_mac(security.pair_secret(code), self.SERVER, self.CLIENT, "key")
        return window.attempt(self.SERVER, self.CLIENT, "key", mac)

    def test_a_code_is_too_long_to_search_for_and_cannot_be_typed_into_an_app_that_would_send_it(self):
        window = security.PairingWindow(Clock())
        self.assertRegex(window.code, "^[A-Z]{16}$")    # an old app's field takes digits only
        self.assertGreater(26 ** len(window.code), 2 ** 75)
        self.assertNotEqual(window.code, security.PairingWindow(Clock()).code)
        self.assertRegex(window.shown(), "^[A-Z]{4}(-[A-Z]{4}){3}$")
        self.assertEqual(window.shown().replace("-", ""), window.code)

    def test_the_proof_and_the_key_are_the_ones_the_app_makes(self):
        # The same values as PairCodeTest.java's: if they differ, no phone can pair.
        secret = security.pair_secret("ABCDEFGHIJKLMNOP")
        self.assertEqual(security.pair_mac(secret, self.SERVER, self.CLIENT, "the-public-key"),
                         "d6663cb8f9a8c8b52040c748d699e65a23be80978b3ab18729d49cfc3b3d5e67")
        self.assertEqual(security.frame_key(secret, self.SERVER, self.CLIENT).hex(),
                         "451be864803ca3f2761dacab78bba3421dd6462f20b310501b42b3e3584402b5")

    def test_a_good_code_works_once(self):
        window = security.PairingWindow(Clock())
        code = window.code
        self.assertEqual(self.attempt(window, code), security.pair_secret(code))
        self.assertFalse(window.open())
        self.assertIsNone(self.attempt(window, code))

    def test_it_closes_after_a_few_wrong_tries(self):
        window = security.PairingWindow(Clock())
        for _ in range(security.PAIR_TRIES):
            self.assertIsNone(self.attempt(window, "WRONGWRONGWRONGW"))
        self.assertIsNone(self.attempt(window, window.code))

    def test_it_expires(self):
        clock = Clock()
        window = security.PairingWindow(clock)
        clock.now += security.PAIR_SECONDS + 1
        self.assertIsNone(self.attempt(window, window.code))

    def test_a_proof_for_another_key_or_connection_or_of_the_wrong_type_counts_as_wrong(self):
        window = security.PairingWindow(Clock())
        mac = security.pair_mac(security.pair_secret(window.code), self.SERVER, self.CLIENT, "key")
        for given in ((self.SERVER, self.CLIENT, "another", mac), (self.CLIENT, self.CLIENT, "key", mac),
                      (self.SERVER, self.SERVER, "key", mac), (self.SERVER, None, "key", mac), (self.SERVER, self.CLIENT, "key", None),
                      (self.SERVER, self.CLIENT, "key", 12345678), (self.SERVER, self.CLIENT, "key", "")):
            window.tries = 0
            self.assertIsNone(window.attempt(*given), given)
            self.assertEqual(window.tries, 1)
        self.assertTrue(window.attempt(self.SERVER, self.CLIENT, "key", mac))


class FailureLimiterTest(unittest.TestCase):
    def test_too_many_failures_close_the_door_for_a_while(self):
        clock = Clock()
        limiter = security.FailureLimiter(clock)
        for _ in range(security.FAILURE_LIMIT):
            self.assertFalse(limiter.closed())
            limiter.failed()
        self.assertTrue(limiter.closed())
        clock.now += security.FAILURE_LOCKOUT + 1
        self.assertFalse(limiter.closed())

    def test_old_failures_are_forgotten(self):
        clock = Clock()
        limiter = security.FailureLimiter(clock)
        for _ in range(security.FAILURE_LIMIT - 1):
            limiter.failed()
        clock.now += security.FAILURE_WINDOW + 1
        limiter.failed()
        self.assertFalse(limiter.closed())


class StorageTest(unittest.TestCase):
    def test_the_token_file_is_private_and_survives_a_restart(self):
        with tempfile.TemporaryDirectory() as folder:
            store = security.PhoneStore(folder)
            self.assertFalse(store.paired)
            self.assertFalse(store.allows("100.64.0.1"))
            token = store.pair("100.64.0.1", KEY.public)
            self.assertEqual(len(token), 64)
            self.assertEqual(stat.S_IMODE(os.stat(store.path).st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(os.stat(store.key_path).st_mode), 0o600)
            again = security.PhoneStore(folder)
            self.assertEqual(again.token, token)
            self.assertTrue(again.allows("100.64.0.1"))
            self.assertFalse(again.allows("100.64.0.2"))
            self.assertEqual(again.key, KEY.public)

    def test_pairing_again_replaces_the_old_token(self):
        with tempfile.TemporaryDirectory() as folder:
            store = security.PhoneStore(folder)
            first = store.pair("100.64.0.1", KEY.public)
            other = PhoneKey()
            self.assertNotEqual(store.pair("100.64.0.2", other.public), first)
            self.assertFalse(store.allows("100.64.0.1"))
            message = security.start_message("n", "r", "7", "m")
            self.assertFalse(store.signed(message, KEY.sign(message)))
            self.assertTrue(store.signed(message, other.sign(message)))

    def test_forgetting_the_phone_removes_its_files_and_its_trust(self):
        with tempfile.TemporaryDirectory() as folder:
            store = security.PhoneStore(folder)
            store.pair("100.64.0.1", KEY.public)
            store.forget()
            store.forget()  # twice is fine
            self.assertFalse(store.paired)
            self.assertFalse(store.allows("100.64.0.1"))
            self.assertEqual(os.listdir(folder), [])
            message = security.start_message("n", "r", "7", "m")
            self.assertFalse(store.signed(message, KEY.sign(message)))
            self.assertFalse(security.PhoneStore(folder).paired)

    def test_a_pairing_lasts_thirty_days(self):
        clock = Clock()
        with tempfile.TemporaryDirectory() as folder:
            store = security.PhoneStore(folder, clock)
            store.pair("100.64.0.1", KEY.public)
            self.assertEqual(store.days_left(), security.PAIRING_DAYS)
            clock.now += (security.PAIRING_DAYS - 1) * 86400
            self.assertFalse(store.expired())
            self.assertEqual(store.days_left(), 1)
            clock.now += 86400
            self.assertTrue(store.expired())
            self.assertTrue(security.PhoneStore(folder, clock).expired())  # a restart doesn't renew it

    def test_a_pairing_from_before_phone_keys_counts_as_none(self):
        with tempfile.TemporaryDirectory() as folder:
            with open(os.path.join(folder, "phone.json"), "w") as f:
                f.write('{"token": "%s", "address": "100.64.0.1"}' % ("ab" * 32))
            store = security.PhoneStore(folder)
            self.assertFalse(store.paired)
            self.assertFalse(store.allows("100.64.0.1"))

    def test_only_a_p256_public_key_is_taken(self):
        security.phone_key(KEY.public)
        for bad in (None, "", "%%%", "YWJj", KEY.public[:-8]):
            with self.assertRaises(ValueError, msg=bad):
                security.phone_key(bad)

    def test_the_state_folder_is_private(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "state")
            security.private_dir(path)
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o700)
            os.chmod(path, 0o755)
            security.private_dir(path)
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o700)

    def test_a_link_is_refused_as_the_state_folder(self):
        with tempfile.TemporaryDirectory() as folder:
            target = os.path.join(folder, "elsewhere")
            os.mkdir(target)
            link = os.path.join(folder, "state")
            os.symlink(target, link)
            with self.assertRaises(security.SecurityError):
                security.private_dir(link)


class SignatureTest(unittest.TestCase):
    def test_only_the_phones_key_over_the_same_words_counts(self):
        message = security.start_message("nonce", "run", "7", "mod")
        signature = KEY.sign(message)
        self.assertTrue(security.signed(KEY.public, message, signature))
        self.assertFalse(security.signed(KEY.public, security.start_message("nonce", "run", "8", "mod"), signature))
        self.assertFalse(security.signed(PhoneKey().public, message, signature))
        for bad in (None, "", "%%%", signature[:-4]):
            self.assertFalse(security.signed(KEY.public, message, bad))
        self.assertFalse(security.signed(None, message, signature))

    def test_a_confirmation_names_the_exact_words_heard(self):
        message = security.confirm_message("nonce", "Say yes to merge the release branch.")
        self.assertNotEqual(message, security.confirm_message("nonce", "Say yes to delete the release branch."))
        self.assertTrue(message.startswith("walkie-confirm|nonce|"))
        self.assertNotIn("merge", message)


class MacTest(unittest.TestCase):
    def test_the_two_sides_prove_different_things(self):
        token = "ab" * 32
        self.assertNotEqual(security.phone_mac(token, "s", "c"), security.gateway_mac(token, "s", "c"))
        self.assertNotEqual(security.phone_mac(token, "s", "c"), security.phone_mac(token, "s", "d"))
        self.assertNotEqual(security.phone_mac(token, "s", "c"), security.phone_mac("cd" * 32, "s", "c"))


if __name__ == "__main__":
    unittest.main()
