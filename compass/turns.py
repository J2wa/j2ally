"""Pure turn policy; no Qt, audio hardware or provider calls."""
import re
from difflib import SequenceMatcher

SPEEDS = {"Fast": (250, 280, 0, 650), "Balanced": (400, 300, 100, 850),
          "Careful": (650, 300, 300, 1200)}


def words(text):
    return re.findall(r"[\w']+", text.lower())


def unfinished(text):
    tokens = words(text)
    return not tokens or tokens[-1] in {"and", "or", "but", "because", "if", "when", "so", "with", "to", "the", "a", "of", "for", "that", "which"} or text.rstrip().endswith((",", ":", "—"))


_SMALLTALK_ONLY = re.compile(
    r"^(?:thanks|thank you|hello|hi everyone|good morning|good afternoon|good evening|"
    r"how are you|how is your day|can you hear me|can you see my screen|are you there|"
    r"is my (?:mic|microphone|audio)|do you hear me)\b"
)

_LEAD_INS = (
    r"(?:(?:so|okay|ok|alright|all right|right|well|great|awesome|nice|cool|sure|yeah|yes|"
    r"um|uh|now|next|first|second|third|also|and|but|got it|makes sense|interesting|"
    r"thanks|thank you|for sure|perfect|wonderful) )+"
)

_QUESTION_START = re.compile(
    r"^(?:" + _LEAD_INS + r")?"
    r"(?:what|what's|why|how|when|where|who|which|can you|could you|would you|do you|did you|"
    r"have you|are you|will you|tell me|describe|explain|walk me|talk me through|talk to me about|"
    r"give me|share|let's talk about|let's discuss|let us talk about|let us discuss|"
    r"i'd like to hear|i'd love to hear|i'd like to know|i'd love to know|"
    r"i want to know|i want to hear|can we talk about|suppose|imagine|how would you)\b"
)

_QUESTION_CLAUSE = re.compile(
    r"\b(?:tell me about|tell me more|walk me through|talk me through|talk to me about|"
    r"give me an example|share an example|describe a time|explain how|explain why|"
    r"can you (?:tell|explain|describe|walk|share|give|elaborate|clarify)|"
    r"could you (?:tell|explain|describe|walk|share|give|elaborate|clarify)|"
    r"would you (?:say|handle|approach|design|build|solve|describe|explain)|"
    r"what (?:is|are|was|were|would|did|do|made|makes|kind of|type of)|"
    r"how (?:do|did|would|have|can|could) you|"
    r"why (?:do|did|would|are) you|"
    r"have you ever|let's talk about|i'd (?:like|love) to (?:hear|know|ask))\b"
)


def is_question(text):
    tokens = words(text)
    if len(tokens) < 3 or unfinished(text):
        return False
    normalized = " ".join(tokens)
    has_qmark = text.rstrip().endswith("?")
    # Reject pure greetings or mic/audio checks (unless followed by a real interview prompt clause).
    if _SMALLTALK_ONLY.match(normalized):
        if not _QUESTION_CLAUSE.search(normalized):
            return False
    return has_qmark or bool(_QUESTION_START.match(normalized)) or bool(_QUESTION_CLAUSE.search(normalized))


def adaptive_wait(text, speed="Fast"):
    _, _, clear, incomplete = SPEEDS[speed]
    return incomplete if unfinished(text) else clear if is_question(text) else max(clear, 450)


def materially_differs(before, after):
    a, b = words(before), words(after)
    if a == b:
        return False
    # Preserve meaning changes even if character edit distance is tiny.
    semantic = {"not", "never", "no", "without"}
    if (set(a) & semantic) != (set(b) & semantic):
        return True
    if re.findall(r"\d+", before) != re.findall(r"\d+", after):
        return True
    if len(b) - len(a) >= 2:
        return True
    return SequenceMatcher(None, a, b).ratio() < .92


class TurnGate:
    def __init__(self):
        self.sent = ""
        self.finalized = False
        self.suppressed = False
        self.last_final = ""

    def speculate(self, text, silence_ms, speed, detector=is_question):
        if self.sent or self.finalized or self.suppressed or speed == "Careful":
            return False
        if silence_ms < SPEEDS[speed][1] or not detector(text):
            return False
        self.sent = text
        return True

    def final(self, text):
        if self.suppressed:
            same_turn = (self.sent and words(text) == words(self.sent)) or (
                self.last_final and words(text) == words(self.last_final)
            )
            if same_turn or not self.finalized:
                self.finalized = True
                self.last_final = text
                return "skip"
            # New distinct question arrived after an earlier failed turn; resume auto-answering.
            self.suppressed = False
            self.sent = ""
            self.last_final = text
            return "start"
        if self.finalized:
            if words(text) == words(self.last_final):
                return "duplicate"
            # A distinct new utterance arrived without an intervening SpeechStarted event.
            self.sent = ""
            self.last_final = text
            return "start"
        self.finalized = True
        self.last_final = text
        if not self.sent:
            return "start"
        return "restart" if materially_differs(self.sent, text) else "keep"
