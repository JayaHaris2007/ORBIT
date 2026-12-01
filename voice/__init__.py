"""Voice processing package for S.P.I.D.E.Y.

Provides Phonon TTS synthesis, speech-to-text integration, audio streaming,
and WebSocket live conversations.
"""

from . import config, sentences, session, text_clean, tts

__all__ = ["config", "sentences", "session", "text_clean", "tts"]
