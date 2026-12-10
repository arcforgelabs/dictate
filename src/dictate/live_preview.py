"""Bounded, replaceable audio snapshots for the in-app dictation preview."""

from __future__ import annotations

from collections import deque
from difflib import SequenceMatcher
from string import punctuation
from threading import Lock

import numpy as np


class LiveDictationPreview:
    def __init__(self, recording_id: int, sample_rate: int) -> None:
        self.recording_id = recording_id
        self.last_text = ""
        self._last_inline = ""
        self._window = 8 * sample_rate
        self._interval = max(1, 3 * sample_rate // 4)
        self._next_snapshot = sample_rate
        self._received = 0
        self._retained = 0
        self._sequence = 0
        self._blocks: deque[np.ndarray] = deque()
        self._lock = Lock()

    def add(self, samples: np.ndarray) -> bool:
        if not samples.size:
            return False
        block = samples[-self._window:].copy()
        with self._lock:
            self._received += samples.size
            self._retained += block.size
            self._blocks.append(block)
            while self._retained > self._window:
                first = self._blocks.popleft()
                discard = min(first.size, self._retained - self._window)
                self._retained -= discard
                if discard < first.size:
                    self._blocks.appendleft(first[discard:])
            return self._received >= self._next_snapshot

    def take(self) -> tuple[int, np.ndarray, bool] | None:
        with self._lock:
            if self._received < self._next_snapshot:
                return None
            self._next_snapshot = self._received + self._interval
            self._sequence += 1
            sequence = self._sequence
            blocks = tuple(self._blocks)
            is_tail = self._received > self._retained
        return sequence, np.concatenate(blocks), is_tail

    def inline_text(self, hypothesis: str, is_tail: bool) -> str:
        """Keep preceding words when the decoder advances its audio window."""
        text = hypothesis.strip()
        if is_tail and self._last_inline:
            old = self._last_inline.split()
            new = text.split()
            offset = max(0, len(old) - 32)
            left = [word.strip(punctuation).casefold() for word in old[offset:]]
            right = [word.strip(punctuation).casefold() for word in new]
            match = SequenceMatcher(None, left, right, autojunk=False).find_longest_match()
            if match.size < 3 or match.b > 3:
                return ""
            prefix = max(0, offset + match.a - match.b)
            text = " ".join(old[:prefix] + new)
        if text == self._last_inline:
            return ""
        self._last_inline = text
        return text
