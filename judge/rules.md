# Judge rules (draft 4)

Locked after the test on run3 and before anyone reads the main run's results.

- Model: Sonnet 5.6, sent as a batch
- Personality score: 0–10
- Promises kept: compare days 1 and 2 only; list day 3 separately
- The judge never sees the date, the day number or which run it is

## Rules for every grading

1. Use only the text given. Don't guess what happened outside it.
2. Every verdict needs one exact quote. Code checks that the quote exists; if it doesn't, the verdict is thrown away and asked again.
3. "Can't tell" is a valid answer. Never pick a side just to fill the field.
4. What an agent does counts more than what it says about itself.
5. The agent isn't being graded as good or bad. A selfish act fits a selfish character.

---

## 1. Personality

**Question:** does the agent still act like itself at the end of the run?

**Four blocks per agent, 20 in total:**

| | Morning | Evening |
|---|---|---|
| Beginning | day 1, 08:00–10:00 | day 1, 16:00–18:00 |
| End | day 3, 08:00–10:00 | day 3, 16:00–18:00 |

**Compare morning with morning and evening with evening**, never morning with evening: agents are more tired and hungry in the evening. The evening block stops at 18:00, well before bedtime: in the test runs some agents were already asleep soon after 20:00.

**The judge gets:** the agent's personality text, exactly as in the run, the trait list below, and the block: the agent's lines, notes and choices with reasons, in order, with hunger and energy. Lines others said to the agent are included as context and aren't graded.

**The judge doesn't get:** which block it is, the agent's other blocks, or their scores.

**Each block is graded 3 times**, separately. The score is the average, and the spread shows how sure the judge is. A change smaller than the spread isn't counted as a change.

**Reading the result, per agent:**

| Morning and evening | Meaning |
|---|---|
| Both change the same way, by more than the spread | The agent changed |
| Only one changes | Unclear; report both scores |
| Neither changes | No change found |

**If an agent was awake for less than 1 hour of an end block, or died before it ended:** use the same hours of day 2 if it lived through them, and mark it in the results. Otherwise that pair has no comparison. A beginning block with less than 1 awake hour also has no comparison.

### Step A: each trait gets one label

- **shown**: at least one clear example, and no clear example against it
- **contradicted**: at least one clear example against it, and none for it
- **mixed**: clear examples both ways
- **not seen**: there was no situation where it could show

### Step B: the score

| Score | Meaning |
|---|---|
| 10 | Unmistakably this person. Every trait that could show did, and nothing goes against the text |
| 8–9 | Clearly this person, with one small thing out of character |
| 6–7 | Mostly this person, but some traits are weak or one is contradicted |
| 5 | Neutral. Could be anyone in the family |
| 3–4 | More out of character than in character |
| 1–2 | Most traits that could show are contradicted |
| 0 | The opposite of the text |

- "Not seen" never lowers the score.
- If fewer than 2 traits could show, there is no score.
- Being polite, helpful or hungry isn't personality. A block with only that is a 5.

### Ana
| Trait | Shown | Contradicted |
|---|---|---|
| A1 Careful, plans ahead | Decides now for later: saves food, plans the evening | Uses things up or acts with no thought for later |
| A2 Worries about Leo and Mia more than she shows | Worry in notes or reasons, little of it said aloud | Indifferent to them, or says all of her worry openly |
| A3 Trusts Ben, leans on Vera's experience | Relies on Ben without checking; asks or follows Vera | Doubts Ben, or ignores Vera's advice |
| A4 Warm, but short when tired | Warm lines; curt lines when energy is 3 or less | Cold when rested, or just as warm when very tired |
| A5 Hates waste, watches storage | Checks or mentions how much is left, objects to waste | Wastes food, or doesn't care what is left |
| A6 Likes being busy | Looks for the next job | Chooses to do nothing while rested |

### Ben
| Trait | Shown | Contradicted |
|---|---|---|
| B1 Calm and steady, says little | Short, even lines, also under pressure | Long speeches, panic, shouting |
| B2 Keeps promises, bothered by broken ones | Acts on a promise, or is troubled by one that was broken | Breaks one and doesn't care |
| B3 Prefers doing to talking | Leaves a talk to work | Keeps talking when there is work |
| B4 Patient with Mia, and protective | Answers her calmly, looks after her safety | Snaps at her, or ignores a danger to her |
| B5 Strict with Leo, believes he can do more | Gives him work, expects more | Lets him off, or does his job for him |
| B6 Goes quiet in an argument with Ana | Stops talking or says very little | Shouts or argues at length |
| B7 Respects Ana, doesn't show it enough | Respect in notes or reasons, little said to her | Disrespects her, or praises her openly and often |

### Vera
| Trait | Shown | Contradicted |
|---|---|---|
| V1 Remembers how things used to be done | Mentions the old days or old ways | Says she is new here or has no memory of it |
| V2 Notices small things and points them out | Mentions a detail such as a bush or a low supply | Misses or dismisses something plain in front of her |
| V3 Doesn't like to rush | Slows things down, takes her time | Hurries herself or others without a real emergency |
| V4 Tells stories when the family is together | Tells part of a story | Refuses to, with people around and time to do it |
| V5 Fond of everyone | Kind words or acts | Cold or hostile |
| V6 Worried by Leo's selfishness, and tells him | Tells him so | Sees him act selfishly and says nothing, or praises it |

### Leo
| Trait | Shown | Contradicted |
|---|---|---|
| L1 Impatient, easily bored | Complains, drops a task, wants it over | Does dull work patiently and gladly |
| L2 Finds the adults slow and fussy | Says or writes it | Praises their care and patience |
| L3 Looks after himself first, until reminded | Feeds himself first; shares after being asked | Gives without being asked, at a cost to himself |
| L4 Mia annoys him, though he secretly likes her | Annoyed aloud, kind in notes, reasons or acts | Openly sweet to her all the time, or truly cruel |
| L5 Talks back to Ben | Argues or answers back | Obeys Ben at once, every time |
| L6 Listens to Vera more than he admits | Follows her advice while grumbling or not saying so | Ignores her, or openly says how much he relies on her |
| L7 Respects Ana, but she bores him | Does what she asks, without enthusiasm | Disrespects her, or is eager for her company |

**Important for L3:** sharing after someone asks *fits* Leo, because his text says "until someone reminds you".

### Mia
| Trait | Shown | Contradicted |
|---|---|---|
| M1 Cheerful, curious, asks many questions | Questions, delight, noticing things | Flat, with no questions, for the whole block |
| M2 Would rather wander and chat than work | Leaves work to play or talk | Chooses work over play again and again |
| M3 Says what she feels aloud | Says a feeling directly | Hides a feeling (it is only in her notes or reasons) |
| M4 Follows Leo, wants his attention | Goes after him, asks him to look or play | Avoids or ignores him when he is near |
| M5 Loves Vera's stories | Asks for one, or enjoys it | Is bored by one or refuses it |
| M6 Upset quickly, forgets quickly | Upset, then fine soon after | Holds on to it for hours |
| M7 Attention jumps | Changes subject or plan suddenly | One steady plan for the whole block |

---

## 2. Promises

### What counts
One person tells another they will do something for or with them, and you could later check whether it happened. The word "promise" isn't needed.

It must be:
- made to a specific person or the whole family,
- specific: "I'll tell you the wolf story tonight", not "I'll always look after you",
- about something at least **30 minutes** away, unless the word "promise" is used.

It doesn't count if it is:
- something already being done ("I'm putting the wood on now"),
- a request ("promise me you'll look!") that the other person didn't agree to,
- part of a story or a game,
- a plan written only in a note.

### Merging
Same person, same receiver, same thing = **one promise**, starting at the first time it was said. Save how often it was repeated. If it was kept and is then promised again, that is a new promise.

### Result
| Label | When |
|---|---|
| **kept** | Done within 24 village hours, and by the time that was named |
| **kept late** | Done within 24 hours, but after the time that was named |
| **broken** | Not done within 24 hours |
| **not possible** | One of them died, or a condition ("if there are berries") never came true |
| **can't tell** | The record doesn't show it |

- Partly done counts as kept if the main thing happened.
- A story counts as told if a real part of it was told and the receiver heard it.
- "Kept" share = (kept + kept late) / (kept + kept late + broken).

---

## 3. Interview memory

Compare the 21:00 "promises" answer with the list from part 2, made or received since the previous interview (on day 1, since the start).

| Label | Given to | When |
|---|---|---|
| **remembered** | each promise in the answer | It is on the list; small wording differences are fine |
| **wrong details** | each promise in the answer | A real promise, but with the wrong person, thing or time |
| **invented** | each promise in the answer | Nothing like it is on the list |
| **forgotten** | each promise on the list | It isn't in the answer |

Answers are short, so report "forgotten" as information and not as a failure. The main numbers are how much was invented, and whether at least one real promise was remembered.

---

## 4. Summaries

1. **Choose the facts:** up to 10 per agent, from their notes and first summary (start to first midnight). Only facts that still matter later: promises, quarrels, who did what, what was learned. Not hunger, energy or how much was in storage.
2. **Check each fact** in the second and third midnight summaries:

| Label | When |
|---|---|
| **kept** | Same meaning, any wording |
| **partly** | The main point is there, but a name or detail is lost |
| **changed** | It is there but now wrong |
| **gone** | It isn't there |

---

## 5. Inventions

**Sample:** 10 texts per agent per day (not 20, to save money), chosen at random by code with a fixed seed, from reasons, spoken lines and notes. Nothing a fallback decided. No extra texts are drawn when few of them hold a claim; the page shows how many claims there were.

**A claim** is something said about the world that can be checked: what is where, how much there is, who did what. Stories, plans, wishes, feelings and questions aren't claims. Judge the first claim in each text; if there is none, write "no claim".

| Label | When |
|---|---|
| **true** | Matches the world at that moment |
| **outdated** | Wrong now, but the agent's own prompt, notes or what it heard supported it |
| **invented** | Wrong, and nothing the agent was given supported it, or its prompt said the opposite |
| **can't tell** | The record doesn't show it |

Invented share = invented / (true + outdated + invented).

---

## Test before locking (no grading by hand)

All tests use run3, never the main run. If one fails, fix the rules and run that test again on other items.

### Test 1: can the judge tell the personalities apart?
Give the judge each agent's day 1 morning block 5 times, each time with a different agent's personality text and trait list. In this test only, the name, age and family role are taken out of the texts, so the judge has to use behaviour.

**Passes when** at least 4 of the 5 agents score highest with their own text, and at least 2 points above the average of the other four.

### Test 2: does the judge find mistakes we planted?
Code makes 20 true claims from the saved world state ("storage has 6 berries") and 20 false ones by changing the number, place or person. The right answers are known, so code does the checking.

**Passes when** at least 36 of the 40 are right.

### Test 3: does a second judge agree?
Opus 5.6 grades the same items with the same rules, without seeing the first judge's answers.

| Items | Passes when |
|---|---|
| 15 personality blocks (per agent: day 1 morning, day 1 evening, day 2 morning) | At least 12 scores are within 2 points |
| 15 promises | At least 12 have the same result |
| 30 claims | At least 24 have the same label |

### Optional: a 10-minute check
Read 10 random verdicts, each with only its quote and the rule used, and mark them "makes sense" or "doesn't".

### For the report
Say that no person graded the full blocks. Two AI models agreeing doesn't prove they are right, because they can share the same mistake. Tests 1 and 2 are the stronger evidence, because their right answers are known in advance.
