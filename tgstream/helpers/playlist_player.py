


import random


class PlaylistPlayer:
    VALID_MODES = ("loop-all", "shuffle", "loop-one", "stop-after-current")

    def __init__(self, manager):
        self.manager = manager
        self._shuffle_queue: list[int] = []
        self._shuffle_known: set[int] = set()

        if not hasattr(self.manager, "current_index"):
            self.manager.current_index = 0

    @property
    def mode(self) -> str:
        m = str(getattr(self.manager, "playback_mode", "loop-all") or "loop-all").lower()
        return m if m in self.VALID_MODES else "loop-all"

    def set_mode(self, mode: str) -> str:
        norm = str(mode or "loop-all").strip().lower()
        if norm not in self.VALID_MODES:
            norm = "loop-all"
        if norm != "shuffle":
            self._shuffle_queue.clear()
            self._shuffle_known.clear()
        if hasattr(self.manager, "set_playback_mode"):
            return self.manager.set_playback_mode(norm)
        self.manager.playback_mode = norm
        self.manager.save()
        return norm

    def _fill_shuffle_queue(self, needed: int = 6):
        pl = self.manager.playlist
        if not pl:
            self._shuffle_queue.clear()
            self._shuffle_known.clear()
            return
        pl_set = set(pl)
        self._shuffle_queue = [mid for mid in self._shuffle_queue if mid in pl_set]
        if self._shuffle_queue and self._shuffle_known:
            for mid in pl_set - self._shuffle_known:
                pos = random.randint(0, len(self._shuffle_queue))
                self._shuffle_queue.insert(pos, mid)
        self._shuffle_known = pl_set

        cur = self.get_current()
        while len(self._shuffle_queue) < needed:
            last_id = self._shuffle_queue[-1] if self._shuffle_queue else cur
            deck = list(pl)
            random.shuffle(deck)
            if len(deck) > 1 and deck[0] == last_id:
                swap_idx = random.randint(1, len(deck) - 1)
                deck[0], deck[swap_idx] = deck[swap_idx], deck[0]
            self._shuffle_queue.extend(deck)



    def _validate_index(self):
        if not self.manager.playlist:
            self.manager.current_index = 0
            return

        if self.manager.current_index >= len(self.manager.playlist):
            self.manager.current_index = 0

        if self.manager.current_index < 0:
            self.manager.current_index = len(self.manager.playlist) - 1


    def get_current(self):
        # auto-sync (safe, lightweight)
        self._validate_index()

        if not self.manager.playlist:
            return None

        return self.manager.playlist[self.manager.current_index]

    def _valid_queue(self) -> list[int]:
        q = getattr(self.manager, "play_next_queue", None)
        if not q:
            return []
        pl_set = set(self.manager.playlist)
        cleaned = [m for m in q if m in pl_set]
        if len(cleaned) != len(q):
            self.manager.play_next_queue = cleaned
        return cleaned

    def get_next(self):
        if not self.manager.playlist:
            return None

        self._validate_index()
        q = self._valid_queue()
        if q:
            return q[0]
        mode = self.mode
        if mode == "loop-one":
            return self.get_current()
        if mode == "stop-after-current":
            return None
        if mode == "shuffle":
            self._fill_shuffle_queue(1)
            return self._shuffle_queue[0] if self._shuffle_queue else self.get_current()

        next_index = self.manager.current_index + 1
        if next_index >= len(self.manager.playlist):
            next_index = 0
        return self.manager.playlist[next_index]

    def peek_upcoming(self, count: int = 4) -> list[int]:
        pl = self.manager.playlist
        if not pl or count <= 0:
            return []
        self._validate_index()
        q = self._valid_queue()
        out = list(q[:count])
        rem = count - len(out)
        if rem <= 0:
            return out
        mode = self.mode
        if mode == "stop-after-current":
            return out
        if mode == "loop-one":
            cur = self.get_current()
            if cur is not None:
                out.extend([cur] * min(rem, len(pl)))
            return out[:count]
        if mode == "shuffle":
            self._fill_shuffle_queue(rem)
            out.extend(self._shuffle_queue[:rem])
            return out[:count]
        n = len(pl)
        for step in range(1, min(rem, n) + 1):
            out.append(pl[(self.manager.current_index + step) % n])
        return out[:count]

    def next(self):
        if not self.manager.playlist:
            return None

        self._validate_index()
        q = self._valid_queue()
        if q:
            nxt = q.pop(0)
            self.manager.play_next_queue = q
            self.manager.current_index = self.manager.playlist.index(nxt)
            self.manager.save()
            return nxt
        mode = self.mode
        if mode == "loop-one":
            self.manager.save()
            return self.get_current()
        if mode == "shuffle":
            self._fill_shuffle_queue(6)
            if self._shuffle_queue:
                nxt = self._shuffle_queue.pop(0)
                if nxt in self.manager.playlist:
                    self.manager.current_index = self.manager.playlist.index(nxt)
                    self._fill_shuffle_queue(6)
                    self.manager.save()
                    return nxt

        self.manager.current_index += 1
        if self.manager.current_index >= len(self.manager.playlist):
            self.manager.current_index = 0

        self.manager.save()
        return self.get_current()

    def previous(self):
        if not self.manager.playlist:
            return None

        self.manager.current_index -= 1

        if self.manager.current_index < 0:
            self.manager.current_index = len(self.manager.playlist) - 1

        self.manager.save()
        return self.get_current()

    def set_current_by_id(self, message_id: int):
        if message_id in self.manager.playlist:
            self.manager.current_index = self.manager.playlist.index(message_id)
            self.manager.save()
            return True
        return False
    
    
    def peek_next(self):
        return self.get_next()


    def status(self):
        return {
            "current_index": self.manager.current_index,
            "current_id": self.get_current(),
            "next_id": self.get_next(),
            "playlist_size": len(self.manager.playlist),
            "mode": self.mode,
        }