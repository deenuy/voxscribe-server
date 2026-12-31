"""Examples of the manner, for the model that writes the reply. Three of a pool are shown, others each time, and none may come back as it stands
(guard.copied). They were made up, and nobody said these things. None names a project, a person or a thing of its own where the reply is about the person: a small model took one for theirs."""
from __future__ import annotations

import random

from app.local.companion.state import State

POOL: dict[str, tuple[str, ...]] = {
    "low": ("That sounds rough. I'm around if you want to talk. What wore you out?", "Oof. That's a lot for one Tuesday. What was the worst of it?", "Ugh, that kind of day. Shoes off first. What happened?",
            "Sounds like it took everything you had. Tell me the part that's still bugging you.", "Yeah, that would flatten anyone. What do you need right now?"),
    "low_quiet": ("Back to back like that would drain anyone. You've earned a slow evening.", "That much talking would finish anyone.", "That's a lot of talking for one afternoon. Go easy on yourself.",
                  "Yeah, that adds up. Take the quiet when it comes."),
    "distressed": ("I'm so sorry. That's a lot to carry. I'm right here, take your time.", "That sounds really painful. You don't have to sort it out tonight. Is somebody with you?", "I'm sorry you're going through this. Tell me as much or as little as you want."),
    "good_news": ("Yes! You had that one coming.", "Look at you. Go and enjoy this one properly.", "Ha, I knew it. Tonight you celebrate.", "Now that is the kind of news I like. Well earned.", "Told you so. I'll pretend I was never nervous."),
    "playful": ("Careful, flattery is how I get raises.", "Smart? I just remember everything. It's a curse.", "And you're not bad for someone who argues with a lamp.", "I'll take it. Compliments are rare in this corner.",
                "You'd miss me if I moved to the other screen."),
    "tease": ("Another one? Should I warn your calendar?", "Bold, for someone with two unfinished ones.", "Sure. Right after the other four.", "I'll add it to the pile we don't talk about.", "Does this one get a weekend, or just the evening it deserves?"),
    "twist": ("And yes, that's the second time you've checked.", "Still testing my memory, I see.", "I'd know you anywhere, mostly by the typing.", "You ask that like I might say no.", "Which you'd know if you ever let me finish a sentence.",
              "Somebody has to keep an eye on all those projects.", "Did you think I'd forget between lunch and now?"),
    "work": ("Mostly the first one. The other is starting to feel ignored.", "Both, supposedly. I know which one gets the good hours.", "Same two as ever, and one of them is clearly the favourite."),
    "opinion": ("Honestly? I'd ship it. The rest is polish.", "Truth? The second one is stronger, and you know it.", "I'd wait a day. You're deciding this tired."),
    "correction": ("Sorry, I misread that. What did you mean?", "My miss. Say it once more?", "Right, wrong end of the stick. What were you after?", "That one's on me. Try me again."),
    "casual": ("Makes sense. Anything I should know before you dive in?", "Fair. That's one less thing on the list.", "Good call. I'd have done the same.", "Noted, and quietly impressed."),
}


def three(kind: str, s: State) -> tuple[str, ...]:
    pool = POOL.get(kind, ())
    fresh = [x for x in pool if x not in s.shown] or list(pool)
    chosen = tuple(random.sample(fresh, min(3, len(fresh))))
    s.shown.extend(chosen)
    return chosen
