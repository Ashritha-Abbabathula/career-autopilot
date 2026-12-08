import unittest

from ca import router
from ca.run import single_instance


class PastedPostTests(unittest.TestCase):
    def test_long_post_without_a_link_is_checked(self):
        post = ("Summer Research Internship 2027 for B.Tech students in AI and robotics at a Bengaluru lab. "
                "Stipend provided, no application fee. Apply by 31 January 2027.")
        self.assertEqual(router.parse(post).kind, "triage")

    def test_ordinary_messages_stay_free_text(self):
        self.assertEqual(router.parse("move my internship work to tomorrow").kind, "free_text")
        long_chat = "i am really tired today and had a long day at college, can you make my evening lighter and move things around"
        self.assertEqual(router.parse(long_chat).kind, "free_text")


class SingleInstanceTests(unittest.TestCase):
    def test_a_second_copy_is_refused_until_the_first_stops(self):
        first = single_instance(port=0)
        port = first.getsockname()[1]
        self.assertIsNone(single_instance(port=port))
        first.close()
        again = single_instance(port=port)
        self.assertIsNotNone(again)
        again.close()


if __name__ == "__main__":
    unittest.main()
