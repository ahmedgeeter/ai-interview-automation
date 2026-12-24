"""
Egyptian Arabic for the interviewer: the prompt, a dialect check and question banks.

Models drift into Modern Standard Arabic (fusha), which sounds wrong next to
Egyptian words. The prompt sets the register, `dialect_issues` spots a drift, and
the interviewer node then asks a model to rewrite that one question.
"""
import re
from typing import List

# Words that Egyptians do not say in conversation, with the word they use instead.
# Only swaps that keep the sentence correct are listed here.
SAFE_SWAPS = {
    "لماذا": "ليه",
    "ماذا": "إيه",
    "كيف": "إزاي",
    "الآن": "دلوقتي",
    "الذي": "اللي",
    "التي": "اللي",
    "الذين": "اللي",
    "لكي": "عشان",
    "أيضا": "كمان",
    "أيضاً": "كمان",
    "ليست": "مش",
    "نحن": "إحنا",
    "أين": "فين",
    "متى": "إمتى",
}

# Fusha words that need the sentence reworded, so a swap is not enough.
FUSHA_ONLY = [
    "هل", "سوف", "هذا", "هذه", "ذلك", "تلك", "هؤلاء", "ليس", "لن", "لم", "لقد",
    "يجب", "ينبغي", "حيث", "بينما", "سنقوم", "تقوم", "قمت", "لديك", "لدينا",
    "يمكنك", "تستطيع", "أخبرني", "حدثني", "اشرح لي", "وضح لنا", "دعنا", "عندما",
    "ماهي", "ما هي", "ما هو", "سيناريو يتطلب", "حبذا", "بيد أن",
]

EGYPTIAN_MARKERS = [
    "إزاي", "ازاي", "إيه", "ايه", "ليه", "فين", "إمتى", "امتى", "ده", "دي", "دول", "كده", "كدا",
    "اللي", "عشان", "علشان", "مش", "بقى", "طب", "طيب", "عندك", "عندنا", "معاك", "دلوقتي",
    "لسه", "برضه", "كمان", "هتعمل", "بتعمل", "عملت", "خلينا", "قولي", "احكيلي", "إنت", "انت",
    "أوي", "حاجة", "بص",
]

_LETTER = r"[\u0621-\u064A\u064B-\u0652]"


def _word(word: str) -> str:
    """Match a whole Arabic word, also after a joined و or ف."""
    return rf"(?<!{_LETTER})([وف]?){re.escape(word)}(?!{_LETTER})"


def dialect_issues(text: str) -> List[str]:
    """Return the fusha words in the text, or a note when nothing in it is Egyptian."""
    found = [w for w in [*SAFE_SWAPS, *FUSHA_ONLY] if re.search(_word(w), text)]
    if not found and not any(re.search(_word(w), text) for w in EGYPTIAN_MARKERS):
        return ["no Egyptian words"]
    return found


def apply_safe_swaps(text: str) -> str:
    for fusha, egyptian in SAFE_SWAPS.items():
        text = re.sub(_word(fusha), lambda m, e=egyptian: m.group(1) + e, text)
    return text


EGYPTIAN_STYLE = """
LANGUAGE: Write ONLY in spoken Egyptian Arabic (عامية مصرية), the way a senior engineer in Cairo talks to a colleague in a real interview. Compose the sentence in Egyptian from the start. Do not write it in English or fusha and then translate it.

How to sound Egyptian:
- Question words: إيه، إزاي، ليه، فين، إمتى، مين، أنهي، قد إيه. The question word usually comes late: "هتعمل إيه؟", "حليتها إزاي؟".
- Verbs: "بتعمل" for the present, "هتعمل" for the future, "ماعملتش" for negation. Use "مش" for "not".
- Connectors: عشان، بس، لو، يعني، اللي، لما، وبعدين، ساعتها، كده، برضه.
- Pointing words follow the noun: "المشكلة دي", "السيستم ده".
- Never use these fusha words: هل، ماذا، لماذا، كيف، سوف، هذا، هذه، الذي، التي، ليس، لن، لم، يجب، يمكنك، لديك، حيث، عندما، تقوم بـ.
- Respectful but relaxed. No street slang ("يا باشا"، "يا صاحبي"، "قشطة"). Address the candidate as "إنت" and don't call them "باشمهندس" in every turn.

English terms:
- Keep a technical term in English letters only when Egyptian engineers say it in English (cache, index, latency, API, deadlock). At most three such terms in one question.
- Say everything else in Egyptian: "ضغط عالي" not "High Load", "وقع" not "Failure".

For the voice: no tashkeel, no bullet points, no brackets, no slashes. Write numbers as words ("خمس ثواني"). Keep each sentence short enough to say in one breath.

React to the answer first, in a few words that fit what was really said, then ask ONE question. Ask about one thing only, in at most 25 words.

Good examples (copy the style, not the content):
- "حلو، بس لو الـ cache وقع فجأة والناس كلها راحت على الـ database، هتعمل إيه ساعتها؟"
- "فاهمك. طب إنت اخترت Postgres ليه في المشروع ده، وإيه اللي كان هيخليك تختار حاجة تانية؟"
- "طيب، قولي على مرة الـ API بقى بطيء عندك. عرفت السبب منين، وحليتها إزاي؟"
- "الإجابة دي ناقصها حاجة. لو اتنين عدلوا نفس الصف في نفس اللحظة، إيه اللي هيحصل؟"

Bad examples (never write like this):
- "كيف تقوم بالتعامل مع الـ High Concurrency لتفادي الـ Bottlenecks؟" (fusha grammar full of English words)
- "ما هي الاستراتيجية التي تتبعها؟" (fusha)
"""

REWRITE_PROMPT = """Rewrite this interview question in natural spoken Egyptian Arabic (عامية مصرية), as an Egyptian engineer would say it out loud.
Keep the meaning, keep it to one or two short sentences, and keep technical terms in English letters.
Do not use any of these words: {issues}.
Return only the rewritten question.

Question: {question}"""

# Asked when no model can be reached. They fit any role, so they stay sensible for every job title.
EGYPTIAN_TECHNICAL = [
    "أهلاً بيك، نورتنا. خلينا نبدأ بشغلك: احكيلي عن أكتر مشروع تعبت فيه، وإيه الجزء اللي إنت عملته بإيدك؟",
    "طيب، في المشروع ده إيه أصعب مشكلة قابلتك، وحليتها إزاي خطوة بخطوة؟",
    "لو السيستم بقى بطيء فجأة والناس بتشتكي، هتبدأ تدور منين، وهتعرف السبب إزاي؟",
    "قولي على قرار تقني أخدته وندمت عليه بعدين. ليه أخدته، ولو رجع بيك الوقت هتعمل إيه؟",
    "لو عدد المستخدمين زاد عشر مرات في أسبوع، إيه أول حاجة هتقع في السيستم بتاعك، وهتلحقها إزاي؟",
    "إزاي بتتأكد إن الكود بتاعك شغال صح قبل ما ينزل للناس؟",
    "لو نزلت تحديث وحاجة مهمة وقعت، هتعمل إيه في أول عشر دقايق؟",
    "آخر حاجة: إيه التقنية اللي حاسس إنك لسه محتاج تتعلمها أكتر، وليه؟",
]
EGYPTIAN_HR = [
    "أهلاً بيك، نورتنا. عرفني بنفسك في دقيقة، وإيه اللي خلاك تقدم على الشغل ده؟",
    "احكيلي عن مرة اختلفت فيها مع حد في التيم. حصل إيه، وخلصت على إيه؟",
    "قولي على مرة كان عندك ضغط شغل كبير ومواعيد قريبة. رتبت شغلك إزاي؟",
    "إيه أكتر غلطة اتعلمت منها في شغلك، وعملت إيه بعدها؟",
    "لو مديرك طلب منك حاجة إنت شايفها غلط، هتتصرف إزاي؟",
    "احكيلي عن مرة ساعدت حد في التيم أو أخدت مسؤولية مش بتاعتك.",
    "إيه أكتر حاجة بتفرق معاك في مكان الشغل، وليه؟",
    "آخر حاجة: شايف نفسك فين بعد سنتين، والشغلانة دي هتساعدك إزاي؟",
]
