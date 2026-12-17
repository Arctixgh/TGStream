import tempfile
import unittest

from tgstream.helpers.playlist_manager import PlaylistManager
from tgstream.helpers.playlist_player import PlaylistPlayer


class TestPlaylistPersistence(unittest.TestCase):
    def test_save_and_load_restores_current_id_even_after_shift(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            pm = PlaylistManager(chat_id=-100999, playlist_dir=tmpdir)
            pm.playlist = [10, 20, 30, 40]
            pm.latest_id = 40
            player = PlaylistPlayer(pm)

            self.assertTrue(player.set_current_by_id(30))
            self.assertEqual(pm.current_index, 2)

            # Simulate playlist file where item 10 was removed and 5 was prepended externally
            pm2 = PlaylistManager(chat_id=-100999, playlist_dir=tmpdir)
            self.assertTrue(pm2.load())
            self.assertEqual(pm2.playlist[pm2.current_index], 30)

            pm2.playlist = [5, 20, 30, 40]
            pm2.current_index = 2  # points to 30
            pm2.save()

            pm3 = PlaylistManager(chat_id=-100999, playlist_dir=tmpdir)
            self.assertTrue(pm3.load())
            self.assertEqual(pm3.playlist[pm3.current_index], 30)

    def test_player_loops_and_removes_safely(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            pm = PlaylistManager(chat_id=-100888, playlist_dir=tmpdir)
            pm.playlist = [100, 200, 300]
            player = PlaylistPlayer(pm)

            self.assertEqual(player.get_current(), 100)
            self.assertEqual(player.previous(), 300)
            self.assertEqual(player.next(), 100)
            self.assertEqual(player.peek_next(), 200)

            self.assertTrue(pm.remove_id(100))
            self.assertEqual(player.get_current(), 200)
            self.assertFalse(pm.remove_id(999))


if __name__ == "__main__":
    unittest.main()
