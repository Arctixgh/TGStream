


class PlaylistPlayer:
    def __init__(self, manager):
        self.manager = manager

        if not hasattr(self.manager, "current_index"):
            self.manager.current_index = 0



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

    def get_next(self):
        if not self.manager.playlist:
            return None

        self._validate_index()

        next_index = self.manager.current_index + 1

        # ALWAYS LOOP
        if next_index >= len(self.manager.playlist):
            next_index = 0

        return self.manager.playlist[next_index]

    def next(self):
        if not self.manager.playlist:
            return None

        self.manager.current_index += 1

        # ALWAYS LOOP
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
            "mode": "loop-always",
        }