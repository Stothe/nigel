# The "Baby Squawkers" — Product Identification and Mechanism Intel

Research date: 2026-07-27
Scope: identifying the baby/newborn FurReal parrot Steve has inbound, and establishing whether it
shares the two-motor cam-stack mechanism of the full-size Squawkers McCaw.

Companion document: `SQUAWKERS_LIMIT_SWITCH_INTEL.md` (the full-size unit).
**That document contains an error this research corrected — see "Correction to the full-size doc" below.**

---

> **Read the MEASURED teardown section first.** This document was written before
> the unit arrived and is largely prediction and desk research. The unit was
> opened on Jul 28 2026 and directly inspected; where the two disagree, the
> teardown wins.

## Bottom line

**It almost certainly does not share the mechanism, and Steve should plan on that.** The product is
near-certainly the **FurReal Friends "Baby Bird"** (Hasbro item #77427, 2008, $12.99, 3× AAA) — a
$13 plush chick from the FurReal *Newborn* budget platform, not a scaled-down Squawkers. The
full-size unit was a $69.99 flagship with two motors, a cam stack, four position switches, six user
sensors, IR remote and voice recognition; the Baby Bird has **one touch sensor in its mouth** and one
canned response (head raises, beak opens, wings flap, chirp). Confidence that these are different
mechanism families: **high**. Confidence in the specific internal details: **low** — nobody has ever
published a teardown of this toy, so everything below the product-identification line is either
Hasbro's own marketing copy or inference from the platform patent.

The single strongest piece of evidence is that Hasbro's patent **US7207859B1 names its embodiment
"FurReal Friends Newborn" verbatim** — the platform the Baby Bird belongs to — and that platform is
described as **a single low-power motor, one cam, a spring-loaded clutch, and no position sensing at
all**, with an explicit cost-saving note about running the cam through 360° in one direction only.
If the Baby Bird follows its own platform patent, it has **zero limit switches**, and Steve's entire
`limit:*` / phase-positioning body of work does not transfer.

**Treat the inspection plan at the bottom as the real deliverable.** Documentation on this toy is not
merely thin — it is absent. No teardown of the Baby Bird, or of any toy in the FurReal Newborn line,
has ever been published anywhere. The vendor who sells replacement boards for the full-size Squawkers
was asked this exact question on HalloweenForum and answered *"I've never dug into the baby parrot but
I would have to say that it probably won't work."* Steve's teardown would be the first on record.

---

## Product identification

### The answer

| Field | Value | Confidence |
|---|---|---|
| Product name | **FURREAL FRIENDS BABY BIRD** | CONFIRMED |
| Species | Parrot / macaw chick | CONFIRMED |
| Release year | 2008 | CONFIRMED |
| Hasbro item # | **77427** (Blue and Violet variant) | CONFIRMED |
| Retail | **$12.99** | CONFIRMED |
| Ages | 4 & Up | CONFIRMED |
| Batteries | **3 × AAA (4.5 V nominal)**, included | CONFIRMED |
| Colour variants | Blue/violet, Blue/yellow, Green/orange (3 known) | LIKELY |
| Included | Plastic baby bottle, adoption certificate | CONFIRMED |
| Approx. size | ~7 in | SPECULATIVE (one resale listing) |

**CONFIRMED — Hasbro's own 2008 product page**, verbatim:

> FURREAL FRIENDS BABY BIRD (Blue and Violet) — "Take care of this sweet baby bird and you'll be
> best friends! Feed your new "feathered" friend his bottle as he raises his head and opens his
> beak! Watch as he flaps his wings while you're playing – just like a real baby bird. And the more
> you play with him, the happier he'll be, making realistic baby bird sounds! [...] Electronic baby
> bird comes with a bottle and an adoption certificate. **Includes 3 "AAA" batteries. Item #: 77427
> Approx. Retail: $ 12.99 Ages: 4 & Up**"

Source: http://web.archive.org/web/20080912203500/http://www.hasbro.com/furreal/default.cfm?page=Products/Detail&product_id=21142

For contrast, the full-size unit from the same archived Hasbro site:

> "SQUAWKERS McCAW the FURREAL FRIENDS Parrot [...] **Item #: 77182 Approx. Retail: $ 69.99 Ages: 5 & Up**"

Source: http://web.archive.org/web/20080122145138/http://www.hasbro.com/furreal/default.cfm?page=Products/Detail&product_id=19354

**A 5.4× price difference between two products in the same brand-year is the headline fact of this
document.** $12.99 in 2008 does not buy two motors, a cam stack, four switches, an IR receiver and a
speech-recognition ASIC.

### CONFIRMED NEGATIVE — there is no "Newborn Squawkers McCaw" and no "Squawkers McCaw Jr."

Every candidate name in the brief was checked and none of them is a real product:

- The FurReal Wiki's **complete page list** (fetched via the MediaWiki API, 100+ pages, all years
  2002–2015+) contains exactly **two** parrots: `Squawkers McCaw` and `Baby Bird`. There is no
  "Newborn Squawkers", no "Squawkers Jr.", no baby macaw of any other name.
  Source: `https://furreal.fandom.com/api.php?action=query&list=allpages&aplimit=500&format=json`
- The wiki's `Category:Birds` contains exactly four toys: Squawkers McCaw, Baby Bird, Baby Duckling,
  Newborn Penguin. Source: https://furreal.fandom.com/wiki/Category:Birds
- The wiki's `List_of_Toys` 2008 section lists `Baby Bird` and `Baby Duckling`; the 2007 section
  lists `Squawkers McCaw`. Source: https://furreal.fandom.com/wiki/List_of_Toys
- Wikipedia's Squawkers McCaw article (availability 2007–2009) mentions no companion, baby, or
  smaller product of any kind. Source: https://en.wikipedia.org/wiki/Squawkers_McCaw

**LIKELY — the "Newborn Squawkers" name in circulation is a resale-listing artefact.** eBay and
Worthpoint lots that pair the two toys carry titles like *"FurReal Friends Squawkers McCaw Talking
Parrot & Newborn Baby Bird w/ bottle"* — two separate products in one lot, which reads as a single
product name if you skim it. Sellers also independently call the Baby Bird "Newborn Baby Bird",
"Baby Parrot", and "Baby Macaw".
Source: https://www.worthpoint.com/worthopedia/furreal-friends-squawkers-mccaw-533292170

### Traps in the resale listings — read before matching your unit against this document

These matter because a mis-identified SKU makes everything downstream wrong.

1. **"Tiki" is not a Hasbro name.** Multiple listings say *"Hasbro FurReal Fur Real Friends Baby
   Parrot Bird Tiki"*, variously dated 2007, 2008, and 2009. "Tiki" appears nowhere in Hasbro's own
   copy, on the wiki, or in the manual. Treat it as a seller/community nickname for the Baby Bird.
   Sources: https://www.ebay.com/p/1640084369 , https://www.etsy.com/listing/1890403179/vintage-2007-hasbro-furreal-fur-real
2. **A wrong MPN is circulating.** eBay's catalogue entry *"FurReal Friends Parrot Baby Bird Orange
   Green Yellow 2009"* lists **MPN 93979** — but 93979 is the item number of the **Newborn Penguin**,
   per the title of Hasbro's own scanned Penguin manual. Either eBay's catalogue is wrong (most
   likely) or there is an undocumented 2009 re-release. **Do not trust MPN 93979 as a Baby Bird
   identifier.** Sources: https://www.ebay.com/p/1640084369 ,
   https://archive.org/details/furreal-friends-newborn-penguin-93979-instruction-manual-2009
3. **Listing years range 2007–2009** for what is one 2008 product. Hasbro's own page is dated 2008.
4. **Not the same as "Rock-A-Too, The Show Bird"** — a much later (2018) FurReal cockatoo, unrelated
   to either unit here.

**If Steve's incoming bird is NOT a small plush parrot chick with a feeding bottle and a battery
door taking 3× AAA, then it is not the Baby Bird and this document does not apply to it.** That is
the one-glance check to run the moment the box opens.

---

## MEASURED — teardown, Jul 28 2026

The unit arrived and was opened. This section supersedes any prediction above
that contradicts it. Everything here is from direct inspection of the physical
unit unless marked otherwise.

### Architecture — CONFIRMED

**One motor, driving a complex cam system** that produces body movement, wing
flap, and beak open, plus a chirp from an onboard sound chip. This is the same
family as the full-size bird: a single rotation, with cam position selecting
which actuator moves. The phase-based approach developed for Nigel's body cam
therefore transfers conceptually.

**A tongue switch activates it, and it runs one fixed motion sequence.** There
is no evident branching or mode selection — press, and it performs its routine.

### The boards

Two PCBs:

| Board | Silkscreen | Notable parts |
|-------|-----------|---------------|
| brown | `E180` | `Q1` (TO-92), `D1`, `C3` (220µF 10V electrolytic), `S1`, `S2`, `SP+/SP-`, `VDD`, `VSS`, `M` |
| green | `77423+003+01` | `U1` — black epoxy chip-on-board — plus `Q3`, `Q4` and assorted SMD passives |

`S1` carries the purple pair. Suspected to be the tongue switch, on the grounds
that the tongue is what activates the toy — **not confirmed by continuity.**

### The original motor drive is UNIDIRECTIONAL — high confidence

The brown board carries a **single `Q1` in TO-92 alongside a single `D1`**. That
is the signature of a one-way low-side drive: one transistor switching the motor
to ground, one flyback diode catching the inductive kick on turn-off. Reversal
needs four switching elements in an H-bridge, and a lone flyback diode across a
motor only makes sense when current flows one way through it.

Read honestly, this is an inference from component count in a photograph, not a
traced schematic. `Q3` and `Q4` on the green board could not be identified at
photo resolution — most likely small-signal parts serving the sound chip or the
switches rather than a power bridge, but that is an assumption. `U1` is a COB
epoxy blob, so its logic is unreadable by inspection at any resolution.

### The cap across the motor terminals is EMI suppression, NOT overvoltage protection

Brushed motors arc at the commutator and inject broadband RF back down their
leads; a small ceramic across the terminals shunts it. Often there are three —
one across the terminals, one from each terminal to the can. It clips spikes
incidentally, but suppression is the purpose.

**Keep it.** This matters directly for anything built on this project's
approach: Nigel counts switch contacts on GPIO interrupts, and brush noise is
exactly what injects spurious edges. Raw open-switch pulse counts on Nigel vary
run to run for one identical lid cycle (measured 1, 2, 1, 1 across four single
blinks), and motor noise is a live suspect for that. Unproven, but do not remove
the caps and then wire switches to an ESP32.

### Power

**3× AAA — 4.5V nominal, sagging toward ~3.6V under load.** So a 3V-class
gearmotor with headroom, not a 6V one.

Driver options, if it is ever driven from an ESP32:

- **TB6612** — what Nigel already uses. VM 2.5–13.5V, logic VCC 2.7–5.5V, so 3V
  and 4.5V are both in spec and no new part is needed. Costs roughly 0.5V across
  the output stage, so at a 3V supply the motor only sees ~2.5V; fine at 4.5V.
- **DRV8833** — 2.7–10.8V, 1.5A/channel, lower on-resistance if more headroom is
  wanted.
- **DRV8837** — 1.8–11V, single bridge, for genuinely low supply voltage.

A single MOSFET would technically suffice for a one-direction motor, but an
H-bridge keeps reverse available to test, which is the open question below.

**If run from Nigel's 5V rail rather than batteries, cap the PWM** — a 3V-class
motor at a full 5V will overspeed and can chew the cam. Roughly 230/255 gives
4.5V-equivalent.

### Realistic control surface

With one motor and a fixed cam sequence, **the only meaningful control is the
speed the mechanism runs through its routine.** There is no independent
actuation to command. That is a much smaller surface than Nigel's, where
direction selects the actuator and phase selects the pose.

### OPEN — does the mechanism tolerate reverse?

Unanswered, and it is the one question worth resolving before any firmware.

The original drive being one-way says nothing about whether the *mechanism*
survives reverse — it is a plain brushed DC motor and an H-bridge will spin it
either way. But Nigel's wings turned out to be forward-only because of a one-way
linkage, and that was got wrong twice on this project before it was measured. If
this cam has a pawl or ratchet, reverse will either do nothing or bind.

**Test when ready:** pull the motor leads off the board, feed ~3V from a bench
supply, and run it both directions. Watch whether reverse drives the cam
cleanly, does nothing, or jams.

### Status — deliberately parked

**The motor is soldered directly to the PCB**, so wiring it out to a driver is
irreversible and would end the unit's stock behaviour permanently. Teardown
stopped there by choice. Nothing further happens until the full-size bird is
back in production; the baby stays returnable to stock until then.

## Confidence-rated findings

### Q1 — Motor count and architecture

**NOT DOCUMENTED for the Baby Bird specifically.** No teardown, repair post, service manual, or
photograph of this toy's internals exists in any source reached. This is a genuine gap, not a
search failure.

**LIKELY — one motor, one cam, spring clutch, no direction-multiplexing.** The reasoning chain, and
its weak link, stated plainly:

Hasbro's US7207859B1 "Realistic animatronic toy" (filed 2005-04-28, granted 2007-04-24, provisional
2004-04-30) explicitly names the product it embodies:

> "A preferred embodiment of the doll is available from the Assignee herein under the product name
> **'FurReal Friends Newborn'**."

and describes the mechanism as:

> "It is preferred that the doll utilize a **single, low power reversible electric motor 1** that is
> able to power the doll's parts for their life-like movements while providing for acceptable
> battery life."

> Claim 1: "a mechanical drive mechanism disposed at the body, the drive mechanism comprising: **a
> clutching mechanism** operative to uncouple the head and body from each other; **a motor, and a cam
> member** linked to the motor; and **a cam follower** [...] the cam follower providing a neck member
> therebetween for contacting the cam member to move the head generally up and down"

> Claim 3: "the clutching mechanism is a **spring-loaded clutch**."

Source: https://www.freepatentsonline.com/7207859.html (Google Patents was returning HTTP 503 during
this research; freepatentsonline serves the same text — https://patents.google.com/patent/US7207859B1/en)

The Baby Bird is categorised under **Newborns** on the FurReal wiki alongside the Newborn Penguin,
Newborn Chimp, Newborn Kitten and Baby Duckling, and Hasbro's own 2008 site navigation grouped its
small pets into "Newborn Puppies & Kittens / Newborn Bears & Wild Cubs / Newborn Farm Animals"
categories separate from "Squawkers McCaw".

**The weak link:** the patent's illustrated embodiment is a newborn **dog or cat with movable eyes**,
filed four years before the Baby Bird shipped. It does not describe wings, a beak, or a bird. A
bird's wing-flap plus head-raise plus beak-open could plausibly need a second cam lobe or a second
motor. **This is inference across a product-category boundary and must not be treated as fact.**

**SPECULATIVE but worth planning for — the motor may be unidirectional.** The patent's closing
paragraph:

> "As an alternative to reversing, the motor may be provided advantageously to **rotate in one
> direction only**, to complete the falling asleep/waking up cycle described by rotating the cam 8
> through 360 degrees **to save on electronic component costs in production**."

A unidirectional motor needs no H-bridge — just a transistor. On a $12.99 toy that saving is
exactly the kind Hasbro would take. **If the Baby Bird's motor is unidirectional, the entire
"reverse direction to select a different actuator" concept from the full-size unit is absent, and so
is any need for a TB6612.** Rated SPECULATIVE because the patent offers this as an option, not a
statement about any shipped product.

### Q2 — Position switches

**NOT DOCUMENTED. No source describes any position switch, limit switch, home sensor, or cam-index
in the Baby Bird or in any FurReal Newborn-line toy.**

**LIKELY — there are none, and motion is open-loop.** Three independent lines of evidence:

1. **The platform patent has no position sensing.** Switches appear in US7207859B1 only as *user*
   inputs: "One or more actuatable switches or sensors provide inputs to the electronic control
   circuit for effecting various movements of the toy." No leaf switch, no microswitch, no cam-lobe
   detection, no end-of-travel sensing, no homing. This is the same confirmed-negative already
   recorded for the full-size unit — but here it lands on the patent that actually names this
   product family.
2. **Stall protection is mechanical, not electrical.** The spring-loaded clutch exists precisely so
   the design does *not* need to know where the mechanism is: drive it, let the clutch slip if
   something jams. A design that solves stall mechanically has no reason to add a position switch.
3. **There is nothing to position.** The toy has one canned response. A single-response toy needs to
   run the cam one revolution and stop — a timer does that. Position feedback buys nothing.

**Rated LIKELY rather than CONFIRMED because absence of evidence is not evidence of absence**, and
because a cheap "cam parks at home" switch is a real thing in toys. Note the full-size unit *does*
have exactly such a switch on its body cam, so Hasbro's designers clearly knew the trick. The
30-second meter test in the inspection plan settles it.

**CONFIRMED — no cam-position sensing appears in ANY Hasbro animatronic patent examined.** Five were
read in full: US7207859B1, US7364489B1 ("Electromechanical toy", granted 2008, sit-up/tail-wag
puppy-kitten cam drive), US6537128B1 ("Interactive toy", Furby-era, single reversible motor into a
~1-inch cam stack driving beak halves), and two abandoned Hasbro applications US20060270312A1 and
US20070123142A1. **None** contains a cam-position switch, home-position detection, encoder, or
position-feedback language of any kind. In every one, the "switches or sensors" are external stimulus
detectors — touch, sound, light, IR — that trigger a bounded motor run. Hasbro's whole documented
design tradition for this class of toy is open-loop.
Sources: https://patents.google.com/patent/US7364489B1/en , https://patents.google.com/patent/US6537128B1/en ,
https://patents.google.com/patent/US20060270312A1/en , https://patents.google.com/patent/US20070123142A1/en

### Q3 — Control board and connector

**NOT DOCUMENTED — nothing whatsoever.** No board photograph, no connector type, no pin count, no
wire colour, no chip marking, for this toy or any FurReal Newborn-line toy.

**LIKELY — 4.5 V from 3× AAA.** CONFIRMED by Hasbro's own product page ("Includes 3 'AAA'
batteries"). Independently corroborated across the platform: the Newborn Penguin manual specifies
"Replace with 3 x 1.5V 'AAA' or LR03 size alkaline", and the Newborn Kitten (item 70058) manual
specifies "3 X 1.5V 'AAA'/LR03 alkaline batteries."
Sources: https://archive.org/details/furreal-friends-newborn-penguin-93979-instruction-manual-2009 ,
https://www.manualslib.com/manual/66017/Hasbro-Furreal-Friends-Newborn-Kitten-70058.html

**LIKELY — TRY ME / OFF / ON slide switch plus battery door, both on the back.** The Penguin manual:
"TRY ME/OFF/ON Switch and battery door on back", and "Locate battery compartment on penguin's back.
Loosen screw on battery door." One secondary source places the Baby Bird's battery compartment on
the *bottom* rather than the back — a small discrepancy, unimportant, but it means don't assume.
Sources: as above; https://howtoadult.com/program-furreal-parrot-8722279.html

**SPECULATIVE — expect an epoxy-blob chip-on-board, not a replaceable module.** A $12.99 2008 toy
with one sensor, one motor and a sound ROM is a textbook COB application: die glued to the PCB,
black epoxy blob over it, no part number, wires soldered directly to pads. **If that is what is
inside, the board is not replaceable the way the full-size one was — it is bypassable only by
cutting the motor and sensor wires and driving them yourself.** No source confirms this; it is
pattern-matching on toy construction of that era and price point. It is, however, the single most
consequential thing to check first, because it determines whether "swap the board" is even a
meaningful plan.

### Q4 — Movement repertoire

**CONFIRMED — head, beak, and wings, all driven together from one trigger.**

Hasbro, on the Baby Bird: *"as he **raises his head and opens his beak**"* ... *"Watch as he **flaps
his wings** while you're playing"*.
Source: http://web.archive.org/web/20080912203500/http://www.hasbro.com/furreal/default.cfm?page=Products/Detail&product_id=21142

The FurReal wiki: *"a single touch sensor in its mouth, which causes the toy to move its **head and
wings** and make chirping noises."* Source: https://furreal.fandom.com/wiki/Baby_Bird

The Newborn Penguin manual — the closest thing to a primary mechanical description available, and
the wiki states the Penguin is "exceptionally similar in functionality to the Baby Bird and Baby
Duckling":

> "Your toy penguin also responds to being 'fed' (or when you press its tongue) by chirping,
> **flapping its wings, and moving its head and beak**."

> "Sleep Mode — if you stop playing with your toy penguin for about a minute, it will go to
> 'sleep.' You can 'wake' it up again by 'feeding' it or pressing its tongue down."

Source: https://archive.org/details/furreal-friends-newborn-penguin-93979-instruction-manual-2009

**CONFIRMED NEGATIVE — no eyelids, no head turn, no body lean, no tail.** Nothing described anywhere
mentions eye or eyelid movement, left-right head rotation, torso bow, or tail motion for the Baby
Bird. The full-size unit's entire backward-cam repertoire (eyelids open/closed, head articulation)
and its forward-cam repertoire (wings + body bow) have no counterpart here beyond "wings flap".

**CONFIRMED — exactly one user input: a touch sensor in the mouth/on the tongue**, pressed by the
bottle. Compare the full-size unit's six sensors (chest microphone, chest IR receiver, forehead
light sensor, and touch sensors on head, beak, tongue and back) plus a remote control.
Sources: https://furreal.fandom.com/wiki/Baby_Bird , https://furreal.fandom.com/wiki/Squawkers_McCaw

**A warning on secondary sources.** Search-engine summaries during this research asserted that the
Baby Bird can "blink its eyes when you wave your hand over its head" and "give a kiss when its beak
is touched." Fetching the cited pages directly shows **no such text exists** — those are features of
the *full-size* Squawkers that a summarizer transplanted onto the baby. Any claim that the Baby Bird
has eye movement or multiple touch zones should be assumed wrong until seen on the actual toy.

### Q5 — Is it the same mechanism scaled down?

**No, on the balance of evidence — and the honest answer is "different platform, internals
unverified."**

| | Squawkers McCaw (full size) | Baby Bird |
|---|---|---|
| Hasbro item # | 77182 | 77427 |
| Year / price | 2007 / $69.99 | 2008 / $12.99 |
| Power | (Steve's unit — known) | 3× AAA, 4.5 V |
| Motors | 2 DC + cam stack, direction-multiplexed | 1 (LIKELY), possibly unidirectional |
| Position switches | 4 (leg cam index, 2 eyelid limits, tongue) | 0 (LIKELY) |
| User sensors | 6 + IR remote + voice recognition | 1 (mouth) |
| Moves | beak, eyelids, head turn, body lean/bow, wings | head raise, beak open, wing flap |
| Responses | 45+ phrases, modes, record/repeat, dance | one canned cycle + sleep mode |

**Is it "mostly a plush with minimal animation"?** Not quite — it does have real motorised motion of
three body parts. But it is one motion, on one trigger, with no articulation Steve can independently
address. Calling it a one-gesture toy is fair. **It is a different design in a different cost class,
sharing only the brand and the species.**

---

## The hacking scene has never opened one — and said so out loud

This is the most useful secondary finding of the research, because it is a direct statement rather
than an absence.

**CONFIRMED — the most prolific Squawkers-hacking board vendor in the haunt community has never
looked inside a baby parrot and doubts his board works with it.** On the HalloweenForum thread "New
all-in-one board for hacking squawkers mccaw", user *sfarr2* asks: *"I've purchased 2 of your
hack-boards and love them. I have a new baby parrot. Will your hack-board work with this little
one?"* — and **J-Man**, maker of the "SQUAWKER TALKERS" replacement board, replies: *"I've never dug
into the baby parrot but I would have to say that it probably won't work."*
Source: https://www.halloweenforum.com/threads/new-all-in-one-board-for-hacking-squawkers-mccaw.167858/page-13

Read that carefully for what it does and does not establish. It **confirms** that (a) a baby parrot
exists and Squawkers hackers own them, (b) nobody in that community had opened one as of that
thread, and (c) the person best placed to know expects a full-size replacement board not to fit. It
does **not** establish anything about the mechanism — J-Man is explicit that he is guessing. Take it
as strong corroboration that the documentation gap is real, and as a mild independent vote for
"different design", not as a mechanism finding.

**CONFIRMED NEGATIVE — no teardown of any FurReal Newborn/Baby-line toy exists publicly.** A sweep of
GitHub (the `furreal` topic returns 31 repos; `furreal baby bird` returns zero), Reddit, Instructables,
Hackaday, Hackster, Adafruit Learning System, HauntForum and the Arduino forum found no teardown,
wiring diagram, board photo, or conversion project for the Baby Bird — or for the Baby Duckling,
Newborn Penguin, Newborn Kitten, or any other toy in the line. Every animatronic-parrot project found
targets the full-size unit. The known full-size reference,
https://github.com/playfultechnology/SquawkersMcGraw, makes no mention of a smaller variant.

So the "shared single-motor cam platform" hypothesis for the Newborn line rests entirely on the
platform patent and on behavioural similarity described in manuals. **No human has published a
photograph of the inside of one of these toys.** Steve's teardown would be the first.

---

## Patents — a dead end for the baby, with one useful exception

**CONFIRMED NEGATIVE — there is no Baby Bird patent.** Extensive Google Patents searching on
assignee Hasbro (and Tiger Electronics) combined with parrot, bird, chick, beak, avian, squawk,
animatronic, and design-patent variants found no utility or design patent naming a parrot chick, a
duckling toy, or the Baby Bird's feature set. Every Hasbro hit on bird/beak keywords was a false
positive.

**CONFIRMED NEGATIVE — US7207859B1 has no continuations, divisionals, or CIPs.** Its family table
lists only itself (application US11/117,130). Its 13 "Cited By" entries contain **no Hasbro patents
at all** — the citing assignees are Cepia, Mattel, Moose Creative, Pacific Cycle and others. There is
no Hasbro follow-on covering a simplified or bird variant.

Adjacent art found, none of which describes a bird and none of which changes the picture:
- **US7364489B1** "Electromechanical toy" (Hasbro, priority 2003-04-30, granted 2008) and its
  continuation **US7901265B1** — cam drive for a puppy/kitten that sits up and wags its tail.
- **US6537128B1** "Interactive toy" (Hasbro, priority 1998-12-15, Furby-era) — a single small
  reversible motor into a compact cam stack driving upper and lower "beak" halves. Establishes that
  the single-motor-cam-plus-clutch concept long predates 2004, but it is a Furby-shaped creature's
  mouth, not a parrot.
- **US20060270312A1** "Interactive animated characters" (Hasbro, filed 2005, **abandoned**) — lists a
  "plume assembly" among its body parts, which is a faint hint that a crested-bird embodiment was
  contemplated. No beak/parrot/bird claim language. SPECULATIVE and probably a red herring.
- **US20070123142A1** (Hasbro, filed 2006, **abandoned**) — limb coordination, not birds.
- **US8662955B1** "Toy figures having multiple cam-actuated moving parts" — **Mattel**, not Hasbro,
  priority 2009. Noted only as industry-adjacent art.

**The useful exception** is the one already covered above: US7207859B1 turns out to be the Newborn
platform patent, which makes it the most relevant document that exists for this toy — just not a
document about this toy.

**Practical read: stop spending time in patent literature.** It has now been searched twice, for two
different products, and has produced exactly one useful fact (the Newborn attribution) and a pile of
confirmed negatives.

---

## Correction to the full-size document

`SQUAWKERS_LIMIT_SWITCH_INTEL.md` states that US7207859B1 "describes exactly the relevant
architecture" for the full-size Squawkers McCaw. **That attribution is wrong and should be fixed.**
The patent names its own embodiment verbatim:

> "A preferred embodiment of the doll is available from the Assignee herein under the product name
> 'FurReal Friends Newborn'."

The patent covers the **Newborn platform** — the cheap plush line — not Squawkers. Its embodiment is
a dog or cat, its motor count is one, and its cam drives a head up and down via a cam follower and
neck member. The full-size Squawkers' two-motor direction-multiplexed cam stack is a *different*
and more elaborate design that this patent does not describe.

The *conclusion* drawn in that document still holds and is unaffected: the patent contains no
cam-position switch, so patent literature does not answer the limit-switch question. But the
finding is now much more interesting than it was, because **the patent that turned out to be the
wrong reference for the full-size unit is very likely the right reference for the baby.**

---

## What nobody documents

Every one of these is a genuine gap. No source reached answers any of them.

1. **Motor count in the Baby Bird.** Zero direct evidence. Everything is platform inference.
2. **Whether the motor is reversible or unidirectional.** Decides whether an H-bridge is needed at
   all. The patent explicitly offers both.
3. **Any position switch, of any kind.** Not confirmed present, not confirmed absent.
4. **Board construction** — COB epoxy blob vs. discrete parts vs. a socketed module. Decides whether
   board replacement is even possible.
5. **Connector type, pin count, pin order, wire colours.** Nothing.
6. **Motor operating voltage and stall current.** Nothing. (Supply is 4.5 V; what the motor actually
   sees may be lower.)
7. **How the three motions are coupled** — one cam with three followers, or a cam plus linkage, or
   separate lobes phased around one revolution. This determines whether beak and wings can ever be
   driven independently or are permanently welded together kinematically.
8. **Cycle duration** — how long one full animation takes. Trivial to measure, impossible to look up.
9. **Whether the cam holds position or spring-returns when the motor stops.** (On the full-size body
   cam Steve measured "holds position". No reason to assume the same here — a spring return is
   cheaper.)
10. **Whether the toy's own sound and motion are on one chip.** If the motor drive and the sound ROM
    share a COB, keeping the original voice while taking over the motion may not be possible.
11. **Production revisions across 2008–2009** and across the three colour variants.

### Sources that were blocked and are worth opening in a browser

None of these was reachable programmatically. Each is a plausible place additional detail exists:

- https://furreal.fandom.com/wiki/Baby_Bird — HTTP 402 (Tollbit) via one path, 403 via another;
  content was eventually recovered through the MediaWiki API instead. Included for completeness.
- https://furreal.fandom.com/wiki/List_of_Toys — HTTP 403 (recovered via API)
- https://animatronic.fandom.com/wiki/Squawkers_McCaw — HTTP 403, never recovered
- https://www.worthpoint.com/worthopedia/furreal-friends-newborn-baby-bird-2075443366 — HTTP 403;
  search snippet suggested a 7" size and a working-condition description. Worth a manual look, as
  Worthpoint archives seller photographs and this is the closest thing to an internals lead found.
- https://www.ebay.com/itm/325844158920 — HTTP 403
- https://www.ebay.com/itm/177998596232 — HTTP 403
- https://preview.manual.guru/preview-manual-for-free-77724/toy-game-hasbro-furreal-friends-baby-bird/
  — the FurReal wiki cites this as the Baby Bird manual. The domain is now dead (parked "Domain
  Details Page"). **A scan of this manual would be the single most valuable missing document**; if
  Steve's unit arrives with its manual, it is worth photographing and uploading to archive.org, as
  the Penguin manual was.
- https://www.halloweenforum.com/threads/new-all-in-one-board-for-hacking-squawkers-mccaw.167858/page-13
  — the J-Man / sfarr2 exchange quoted above was recovered from a search snippet only; the page
  itself is behind the Tollbit 402 wall. **This is the highest-value URL in the list** — the thread
  runs to at least 13 pages and is the only place a Squawkers hacker has ever been asked about the
  baby. Worth opening in a browser and reading around the quote.
- Still-unreachable full-size threads, carried over from the previous research and unchanged:
  https://www.halloweenforum.com/threads/wip-squawkers-remake-for-pirate-yarrrd-2016.146919/ (402),
  https://www.hauntforum.com/threads/squawkers-mccaw-hack.10008/ (402),
  https://forums.lightorama.com/topic/36919-animatronic-hacking-into-a-robotic-parrot/ (403)

---

## Inspection plan for when it arrives

This is the deliverable. Budget about an hour. Order matters — each step gates the next.

### Phase 0 — identify the thing before touching a screwdriver (2 minutes)

1. **Confirm it is the Baby Bird.** Small plush parrot chick, roughly 7 inches, feeding bottle,
   TRY ME/OFF/ON slide switch. Look for a moulded or printed item number — expect **77427**, or a
   variant number for the other two colourways. Photograph any label and tush tag: the tag usually
   carries the item number, year, and factory code, and is the only provenance the toy will ever
   have. **If it does not match, stop and re-read the identification section — everything below
   assumes the Baby Bird.**
2. **Run it once, on its own batteries, before opening it.** Press the tongue. Video it in slow
   motion from the side and from the front. You want: how long one cycle lasts, whether head/beak/
   wings move in lockstep or in sequence, and — critically — **whether the mechanism ends where it
   started**. Time the cycle with the video's frame counter. This is data you cannot get once it is
   apart, and it is worth more than anything in this document.
3. **Wait out the sleep timeout** (~1 minute on the Penguin) and confirm it exists here too. If it
   sleeps, the controller has a timer, which is another hint of open-loop design.
4. **Listen at the end of the cycle.** A distinct clunk or click as it stops suggests a mechanical
   detent or a switch. A soft coast to a stop suggests a pure timer.

### Phase 1 — open it (10 minutes)

Batteries out first.

5. Screws are normally under the plush on the belly seam or behind the battery door. Expect Phillips
   or a triangular security bit. Open the seam rather than cutting the plush if you can; the fur is
   usually glued to a plastic shell that unclips.
6. **Photograph everything before disturbing it** — board, wire routing, connector, gearbox, cam,
   from several angles. Wire colours in these toys are inconsistent between production runs, so your
   own photos will be more reliable than anything published.

### Phase 2 — the four questions, answered by sight (15 minutes)

7. **Count the motors.** Look for cylindrical cans, typically 10–15 mm diameter with a worm on the
   shaft. One can = one motor. **This is the answer to the most important question and it takes ten
   seconds once the shell is open.**

8. **Cam stack or servos?** They are unmistakable once you know the tells:
   - **Cam stack:** a motor can driving a worm into a stack of spur gears, with the final large gear
     carrying moulded lobes, grooves, or eccentric pins. Plastic arms (cam followers) ride on those
     lobes and run off to the head/wings. Two wires to the motor. No electronics on the gearbox.
   - **Servo:** a rectangular sealed box, **three** wires (usually red/black/white or
     red/brown/orange), a splined output horn, and a potentiometer visible inside if the case is
     open. Almost certainly not present at this price point — but confirm rather than assume.
   - **Neither:** a solenoid or a vibration motor (an off-centre weight on a shaft, no gearbox).
     Would mean essentially no controllable articulation.

9. **Trace what the cam drives.** Follow each cam follower to its destination. Write down which lobe
   moves the head, which the beak, which the wings, and whether one lobe drives more than one part.
   Rotate the mechanism **by hand** through a full revolution and watch. This answers gap 7 and
   determines the ceiling on what the toy can ever be made to do.

10. **Directional clutch or plain gearbox?** Two tests:
    - *By hand, both ways.* Turn the final gear forward, then backward. A plain gearbox does the
      same thing in reverse, just backwards. A **directional clutch or ratchet** engages one path
      forward and either freewheels, clicks, or engages a *different* path backward.
    - *Listen for the slip.* The platform patent specifies a **spring-loaded clutch** for stall
      protection. Hold the head still and drive the motor gently: a spring clutch makes a distinct
      repeating click/buzz as it slips. That is stall protection, **not** a direction-selecting
      clutch — do not confuse the two. A stall clutch also means **the cam can lose its phase
      relationship to the motor**, which by itself would make open-loop timing unreliable and is
      worth knowing early.

11. **Look for any switch at all.** You are looking for a small leaf/blade contact or a microswitch
    positioned so a gear lobe or cam face can press it. Check the underside of the final gear and the
    gearbox housing near it — that is where a cam index lives if there is one. **Expect to find
    nothing.** Also identify the tongue/mouth sensor, which will be a switch but is a *user input*,
    not position feedback — do not mistake one for the other. Follow the wires: the mouth switch's
    pair runs forward into the head.

12. **Assess the board.** Is the IC a **black epoxy blob** bonded straight to the PCB (COB)? Or a
    packaged chip with legs and a readable part number? Photograph the silkscreen, note any `SW`,
    `M`, `SP` designators, and count the wires leaving the board and where each goes. Note whether
    the motor wires terminate in a **connector** or are **soldered directly** — this decides whether
    you can tap in non-destructively.

### Phase 3 — meter work (15 minutes, batteries out)

13. **Ring out every wire pair** and build your own table: two wires to the motor, two to the mouth
    switch, two or three to the battery/slide switch, two to the speaker. Label them physically as
    you go.
14. **Motor identification.** Across the two suspected motor wires you should read a low resistance,
    typically **5–40 Ω**, and it should *change slightly as you turn the shaft* (commutator segments).
    An open circuit or a very high reading means you are not on the motor.
15. **Hunt for a position switch with the meter — the decisive test.** Meter in continuity/beep mode.
    Probe each remaining wire pair in turn while **slowly rotating the mechanism by hand through
    several full revolutions**.
    - **Beeps once per revolution** → there *is* a cam index. Excellent news; note where in the cycle
      it fires relative to the visible pose, exactly as was done for the full-size body cam.
    - **Beeps only when you press the tongue** → that is the user sensor, and there is no position
      feedback. Expected outcome.
    - **Never beeps** → not a switch pair.
    Also check the **mouth switch's resting state**: open at rest (normally-open) is expected; a dead
    short at rest inverts the logic.
16. **Check switch-to-motor isolation.** Probe the mouth switch's wires against each motor terminal.
    You want **open**. Shared return paths on a 4.5 V toy with an unfiltered brushed motor are a
    real source of false triggering.
17. **Measure the motor's actual supply.** With batteries in and the toy running, meter across the
    motor terminals. Fresh alkalines give 4.5–4.8 V open-circuit, but the motor may see 3 V through a
    dropper or a PWM'd drive. **Whatever it actually sees is the voltage your driver must supply** —
    a TB6612 at 4.5 V will overdrive a motor specced for 3 V and cook the gearbox.
18. **Measure stall current.** Hold the mechanism, meter in series, note the peak. On a toy this size
    expect a few hundred mA. This sizes the driver and tells you whether a TB6612 is overkill (it
    probably is — a single small H-bridge or even a MOSFET would do).

### Phase 4 — the decision

19. With motor count, switch presence, drive voltage and stall current in hand, the plan writes
    itself:
    - **One unidirectional motor, no switches** (most likely): there is nothing to position. Drive
      the motor with a single MOSFET, trigger the cycle, time it. Optionally add your own index —
      see below.
    - **One reversible motor, no switches:** small H-bridge, and the two directions may or may not do
      different things. Test by driving each way and watching.
    - **Any position switch present:** genuinely good news, and a meaningful chunk of Steve's
      existing work becomes reusable. Characterise it exactly as the body cam was characterised.
20. **If there are no switches and you want closed-loop control anyway, add your own index.** This is
    a well-trodden fix and is easier on a small cam than it sounds: glue a small magnet to the final
    gear and mount a hall sensor or reed switch beside it, or fit an optical interrupter across a
    slot cut in the gear web. Either gives exactly the one-pulse-per-revolution index the full-size
    body cam provides for free — **at which point Steve's entire existing `limit:*` toolchain applies
    unchanged.** That is a strong argument for doing it.

---

## What transfers from the full-size work

Being specific, since this is the point of the exercise. Assuming the likely case — **one motor, no
position switch**:

### Transfers directly, regardless of what is inside

- **The bench method itself.** The approach that worked on the body cam — instrument first, drive the
  motor, capture timing in firmware, prove the signal is mechanical rather than electrical noise
  before believing it — is entirely portable. The specific proof techniques are reusable verbatim:
  noise floor with the motor off, lead unplugged with the motor driven hard, and above all **checking
  that two independent intervals scale by the same ratio when PWM changes**. That last test is the
  one that distinguishes real mechanics from induced noise, and it will work here too.
- **The debounce reasoning.** The finding that the raw contact showed many spurious sub-millisecond
  dips per revolution, and that a 5 ms window rejected all of them while a 1 ms window would not, is
  a property of cheap toy switch contacts near a brushed motor. It will apply to the mouth switch
  here immediately, and to any index switch added later.
- **"Catch the edge, don't poll the state."** The full-size body index closes for only ~1.6% of a
  revolution. Any cam index on the baby will be similarly narrow. The ISR-based capture approach is
  the right one from the start.
- **The mandatory-timeout discipline.** An index is not a limit; nothing mechanically stops a motor
  driven under a run-until-edge loop. This applies with more force here, not less, because the toy is
  smaller and its gearbox is more fragile.
- **Brake rather than coast when stopping**, for repeatable park position.

### Needs complete re-measurement, and none of the numbers carry over

- **The period table.** Every entry — the PWM-to-revolution-period mapping across the whole range up
  to PWM 100, the 3.78 s at PWM 180 and 6.26 s at PWM 120 figures — is a property of one specific
  motor, gearbox ratio, and supply voltage. A different motor at 4.5 V shares none of it. The
  *shape* of the table (period scaling inversely with duty, closure duty staying roughly constant)
  should hold, so the measurement procedure is reusable even though every number must be rebuilt
  from scratch.
- **Closure duration and duty cycle figures** (~62 ms / ~97 ms, ~1.6% duty). Same reasoning.
- **The measured bounce ceiling** (154 µs) — plausible to carry as a working assumption, but it is a
  property of that specific switch's contacts and this toy may not even have a switch.
- **The observation that the body cam holds position when the motor stops.** Do not assume this
  transfers; a spring return is cheaper and equally likely on a $13 toy. Phase 2 step 9 checks it.
  If the baby's cam *does* spring back, every move must begin with a re-home, and open-loop phase
  tracking is dead on arrival.
- **Motor drive parameters.** 4.5 V nominal against the full-size unit's supply, and a much smaller
  motor. PWM values do not carry over even approximately.

### Useless if there is no position switch — which is the likely case

- **The `limit:*` command set as a control mechanism.** ISR edge capture, the `micros()` ring buffer,
  debounced-state derivation, index counting. With no switch there is no edge to capture. **Note the
  important exception: it remains useful as a bench instrument**, because it will happily
  characterise the *mouth switch* (bounce, contact behaviour), and it becomes fully useful again the
  moment a magnet-and-hall index is added. Keep the code; it is a few hours of work that would
  otherwise be redone.
- **Phase-based positioning.** Requires a known cam angle. With no index, there is no phase — only
  "run the motor for N milliseconds and hope." Motor speed varies with battery voltage and load, so
  open-loop phase estimation drifts and cannot be re-synced. **This is the single largest piece of
  work that does not transfer.**
- **Homing at boot / re-home when the estimate goes stale.** Nothing to home to.
- **The park offset concept** ("run until edge, then continue N ms"). No edge, no offset.

### Does not transfer for a different reason — the mechanism simply is not there

- **The gesture vocabulary.** It is built on poses composed from head turn, body lean, wings, and
  eyelids, with forward and backward cam directions selecting different actuator groups. The Baby
  Bird has **no eyelids, no head turn, and no body lean** — only head raise, beak open, and wing
  flap, and those three are LIKELY mechanically welded together on one cam. Even with a perfect
  position index, there is only one degree of freedom to command. **The vocabulary does not port; at
  best a small number of the gestures degrade into "how far through the single cycle to stop."**
- **The tongue fiducial and the measured 3.3:1 head-turn-to-lean ratio.** Both describe axes the
  baby does not have.
- **Anything derived from direction-multiplexed cams** — forward drives wings and bow, backward
  drives head articulation. If the baby's motor is unidirectional, this concept has no counterpart at
  all.

### The honest summary

If the likely case holds, what Steve gets from the baby is **a second, much simpler bird with one
gesture** — useful as a companion prop, a sound platform, or a testbed, but not a second Nigel. The
calibration work does not transfer; the *methodology* does, completely. And if the teardown turns up
a second motor or a cam index switch, that judgement should be revisited immediately — those two
findings are the ones that would change the answer, and both are visible within ten minutes of
opening the shell.

---

## Source list

Primary (Hasbro / patent / official manuals):
- http://web.archive.org/web/20080912203500/http://www.hasbro.com/furreal/default.cfm?page=Products/Detail&product_id=21142
  — **the key source**: Hasbro's own Baby Bird page. Item #77427, $12.99, 3× AAA, movement description
- http://web.archive.org/web/20080122145138/http://www.hasbro.com/furreal/default.cfm?page=Products/Detail&product_id=19354
  — Hasbro's Squawkers McCaw page. Item #77182, $69.99 (the price contrast)
- https://www.freepatentsonline.com/7207859.html — US7207859B1 full text, naming "FurReal Friends
  Newborn" and describing the single-motor/cam/spring-clutch platform
  (mirror: https://patents.google.com/patent/US7207859B1/en — returned HTTP 503 during this research)
- https://patents.google.com/patent/US7364489B1/en , https://patents.google.com/patent/US6537128B1/en ,
  https://patents.google.com/patent/US20060270312A1/en , https://patents.google.com/patent/US20070123142A1/en
  — the four other Hasbro patents read in full; all confirmed negative on cam-position sensing
- https://archive.org/details/furreal-friends-newborn-penguin-93979-instruction-manual-2009 — scanned
  Newborn Penguin manual; the best available primary description of the platform's behaviour
- https://www.manualslib.com/manual/66017/Hasbro-Furreal-Friends-Newborn-Kitten-70058.html — Newborn
  Kitten manual, corroborating 3× AAA across the platform

Secondary:
- https://furreal.fandom.com/wiki/Baby_Bird — Baby Bird: 2008, single mouth sensor, head + wings,
  three colour variants, "virtually identical to the Baby Duckling"
- https://furreal.fandom.com/wiki/Baby_Duckling — sibling product, same platform
- https://furreal.fandom.com/wiki/Newborn_Penguin — "exceptionally similar in functionality to the
  Baby Bird and Baby Duckling"
- https://furreal.fandom.com/wiki/Squawkers_McCaw — full-size feature list, six sensors
- https://furreal.fandom.com/wiki/Category:Birds — only four birds in the entire line
- https://furreal.fandom.com/wiki/List_of_Toys — complete product list by year
- https://en.wikipedia.org/wiki/Squawkers_McCaw — 2007–2009 availability; no baby version mentioned
- https://howtoadult.com/program-furreal-parrot-8722279.html — Baby Bird battery/operation notes
- https://www.ebay.com/p/1640084369 — the "Tiki" nickname and the incorrect MPN 93979
- https://www.worthpoint.com/worthopedia/furreal-friends-squawkers-mccaw-533292170 — the combined-lot
  listing that likely generated the "Newborn Squawkers McCaw" name
- https://www.halloweenforum.com/threads/new-all-in-one-board-for-hacking-squawkers-mccaw.167858/page-13
  — J-Man ("SQUAWKER TALKERS" board): *"I've never dug into the baby parrot but I would have to say
  that it probably won't work."* Recovered from a search snippet; page itself 402
- https://github.com/playfultechnology/SquawkersMcGraw — the full-size reference project; confirmed
  to make no mention of any smaller or baby variant

Blocked or dead (listed above in "What nobody documents"), most valuable first:
- https://preview.manual.guru/preview-manual-for-free-77724/toy-game-hasbro-furreal-friends-baby-bird/ (domain dead)
- https://www.worthpoint.com/worthopedia/furreal-friends-newborn-baby-bird-2075443366 (403)
- https://animatronic.fandom.com/wiki/Squawkers_McCaw (403)
