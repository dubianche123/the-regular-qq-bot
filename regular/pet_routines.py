"""Interruptible, stationary everyday routines for the desktop companion."""

from regular.pet_repertoire import curated_actions
from regular.pet_rest import entering_rest, furniture_episode

# Each story requires every named beat, preserving cause and effect.
# Compatibility for old asset folders; complete character episodes take priority.
STORIES = {
    "tea": ("dragon_fire_kettle", "life_tea_pour", "life_tea_cool", "life_tea_sip"),
    "treasure": ("dragon_treasure_find", "dragon_treasure_polish", "dragon_treasure_count", "dragon_treasure_hide"),
    "comic": ("life_comic_open", "life_comic_turn", "life_comic_amused"),
    "sketch": ("life_pencil_sharpen", "dragon_craft_sketch", "life_book_doodle"),
    "message": ("life_phone_notice", "life_phone_read", "life_phone_reply"),
    "stretch": ("life_clock_check", "life_wrist_stretch", "life_shoulder_roll", "life_water"),
}

AMBIENT_ROLES = frozenset({"play", "toy", "study", "curious", "magic", "fire", "craft",
                           "garden", "treasure", "music", "eat", "snack", "tea", "rest", "care"})
# Quiet accompaniment excludes animated play, flames, magic and performance.
QUIET_ROLES = frozenset({"study", "craft", "garden", "eat", "snack", "tea", "rest", "care"})
QUIET_STORIES = frozenset({"tea", "comic", "sketch", "stretch"})
DAILY_MAGIC = ("magic_daily_cola", "magic_daily_roast", "magic_daily_scarf",
               "magic_daily_brush", "magic_daily_mend")
MOOD_HOLDS = {"mood_pout": "mood_pout_hold", "mood_tail_hug": "mood_tail_hold",
              "mood_wing_bridle": "mood_wing_bridle_hold", "mood_tail_flick": "mood_tail_flick_hold"}

# Each branch includes its result and cleanup. Tuple durations are long stays.
EPISODES = {
    "viewer": (
        (("scene_glass_hello", None),),
        (("scene_fog_wipe", None),),
        (("scene_diary_hide", None),),
        (("daily_quiet_space", None),),
    ),
    "sweet": (
        (("scene_sweet_share", None),),
        (("scene_sweet_hide", None),),
        (("scene_sweet_sneak", None), ("scene_sweet_caught", None)),
        (("scene_sweet_sneak", None), ("scene_sweet_share_more", None)),
        (("daily_last_cookie", None),),
    ),
    "fire": (
        (("scene_fire_controlled", None),),
        (("scene_fire_overdo", None), ("scene_fire_startled", None), ("scene_fire_recover", None)),
        (("daily_lamp_shelter", None),),
        (("daily_audience_prepare", None), ("scene_fire_controlled", None)),
    ),
    "wonder": (
        (("dragon_magic_flower", None),),
        (("dragon_magic_snow", None),),
        (("daily_curious_feather", None),),
    ),
    "chair": (furniture_episode("chair"),),
    "sofa": (furniture_episode("sofa"),),
    "sleepy_read": (
        (("life_comic_turn", 8.0), ("scene_sleepy_book", None), ("life_bookmark_place", 4.0)),
        (("daily_book_hug_sleep", None), ("daily_book_sleep_hold", (35, 60))),
    ),
    # Each new prop story starts within its own sheet. A new paperback is not
    # spliced onto the old comic, and the second cup exists from the first beat.
    "tea_kindness": ((("daily_second_cup", None),),),
    "keepsake": ((("daily_old_keepsake", None),),),
    "collection": ((("daily_gem_release", None),),),
    "gift": ((("daily_painting_gift", None),),),
    "tired_game": ((("daily_game_set_down", None),),),
    "joy": ((("daily_joy_tail_catch", None),),),
    "low": ((("daily_low_tail_comfort", None),),),
    "daily_magic": tuple(((name, None),) for name in DAILY_MAGIC),
}
QUIET_EPISODES = frozenset({"viewer", "sweet", "chair", "sofa", "sleepy_read", "tea_kindness",
                            "keepsake", "collection", "gift", "tired_game", "low"})

# Exact object compatibility, not the broad family (both instruments are
# "strings"). The last clip puts that same object away and ends empty-handed.
_WORK_ENDINGS = ("ending_work_clear", "ending_work_pause", "ending_work_put_away")
ACTIVITY_ENDINGS = {
    "life_laptop_type": _WORK_ENDINGS,
    "life_laptop_think": _WORK_ENDINGS,
    "dragon_music_ukulele": ("ending_ukulele_resolve", "ending_ukulele_sour", "ending_ukulele_put_away"),
    "dragon_music_kalimba": ("ending_kalimba_linger", "ending_kalimba_drowsy", "ending_kalimba_put_away"),
}


def _activity_ending(rng, actions, clip, *, mood, energy, quiet, sleepy, recent_clips):
    first, second, cleanup = ACTIVITY_ENDINGS[clip]
    if cleanup not in actions:
        return []                       # Never leave a new result without its matching cleanup.
    ending = [(cleanup, None)]
    if rng.random() >= (0.18 if quiet else 0.28):
        return ending                   # Most activities simply finish quietly.
    if clip in ("life_laptop_type", "life_laptop_think"):
        secondary = max(0.1, min(0.9, 0.25 + max(0.0, 0.6 - energy) * 0.9
                                + max(0.0, -mood) * 0.35 - max(0.0, mood) * 0.15
                                + (0.35 if sleepy else 0.0)))
    elif clip == "dragon_music_ukulele":
        secondary = 0.2 if not quiet and (energy < 0.5 or mood < -0.15) else 0.0
    else:                               # Only this exact kalimba may become drowsy.
        secondary = 0.7 if sleepy else 0.55 if energy < 0.5 else 0.0
    options = [(name, weight) for name, weight in ((first, 1 - secondary), (second, secondary))
               if weight > 0]
    pick = rng.random() * sum(weight for _, weight in options)
    chosen = options[-1][0]
    for name, weight in options:
        pick -= weight
        if pick <= 0:
            chosen = name
            break
    latest = next((name for name in reversed(tuple(recent_clips)) if name in (first, second)), None)
    # Suppress a repeat after the probability draw. Promoting a "fresh" result
    # here would make the rare wrong note / tired pause happen more often.
    return ending if chosen not in actions or chosen == latest else [(chosen, None), *ending]


def _choose_ending(rng, options, recent_clips=(), *, empty_cue=None):
    """Avoid repeating the distinguishing beat, even with a shared final pose.

    History contains played clips, so an interrupted, unplayed result does not
    count. An empty ending is an intentional quiet continuation of the activity.
    """
    recent = tuple(recent_clips)
    counts = {}
    for _, beats in options:
        for name in {name for name, _ in beats}:
            counts[name] = counts.get(name, 0) + 1
    common = max(counts.values(), default=0)
    choices = []
    for weight, beats in options:
        cue = next((name for name, _ in beats if counts[name] < common),
                   beats[-1][0] if beats else empty_cue)
        choices.append((weight, beats, cue))
    fresh = [choice for choice in choices if choice[2] not in recent]
    if fresh:
        choices = fresh
    else:
        # A hot-tea scene ends in the same relaxed sip as a successful one.
        # Prefer the longer complete match at the same end of the played history.
        has_quiet_ending = any(not beats for _, beats, _ in choices)
        history = recent if has_quiet_ending else tuple(name for name in recent if name != empty_cue)
        played = []
        for _, beats, cue in choices:
            signature = tuple(name for name, _ in beats if name != empty_cue) or (empty_cue,)
            for end in range(len(signature), len(history) + 1):
                if history[end - len(signature):end] == signature:
                    played.append((end, len(signature), cue))
        endings = {cue for _, _, cue in choices}
        latest = (max(played, key=lambda item: item[:2])[2] if played else
                  next((name for name in reversed(recent) if name in endings), None))
        different = [choice for choice in choices if choice[2] != latest]
        choices = different or choices
    pick = rng.random() * sum(weight for weight, _, _ in choices)
    for weight, beats, _ in choices:
        pick -= weight
        if pick <= 0:
            return beats
    return choices[-1][1]


def _one_pass(actions, name):
    spec = actions.get(name, {})
    seconds = len(spec.get("sequence", (0, 1, 2, 3))) / spec["fps"] if spec.get("loop") else None
    return name, seconds


def activity_sequence(rng, actions, clip, duration, *, mood=0.0, energy=1.0, quiet=False,
                      sleepy=False, recent_clips=()):
    """Keep an activity and its locally chosen result in the same interruptible plan.

    These are her desktop games and doodles, not results of QQ/API work. Choose
    once when planning; interruption discards the unfinished ending naturally.
    Missing adopted art leaves the original activity alone.
    """
    spec = actions.get(clip, {})
    family = {"gamepad": "game", "paint": "floating_canvas", "tea": "tea_time"}.get(
        clip, spec.get("family"))
    main = [(clip, duration)]
    if clip in ACTIVITY_ENDINGS:
        return main + _activity_ending(rng, actions, clip, mood=mood, energy=energy,
                                      quiet=quiet, sleepy=sleepy, recent_clips=recent_clips)
    options = []
    if family == "game" and not quiet:
        # Tired/frustrated play is more likely to go wrong; she still likes a rematch.
        win = max(0.2, min(0.8, 0.4 + energy * 0.3 + mood * 0.15))
        retry = 0.35 + energy * 0.4
        rematch = [("scene_game_loss", None), ("scene_game_rematch", None), (clip, rng.uniform(6, 10))]
        options = [(win, [("scene_game_win", None)]),
                   ((1 - win) * retry * win, rematch + [("scene_game_win", None)]),
                   ((1 - win) * retry * (1 - win), rematch + [("scene_game_loss", None)]),
                   ((1 - win) * (1 - retry), [("scene_game_loss", None)])]
    elif family == "floating_canvas":
        options = [(0.6, [("scene_paint_proud", None)]),
                   (0.4, [("scene_paint_rework", None), (clip, rng.uniform(6, 10)),
                          ("scene_paint_proud", None)])]
        if not quiet:
            options.append((0.3, [("scene_paint_cheek", None)]))
    elif family == "tea_time":
        options = [(1.0, [("scene_tea_relax", None)])]
        if not quiet and clip != "life_tea_cool":
            # Her own dragon fire heats water quickly, and eagerness beats caution.
            options.append((0.4 + max(0.0, mood) * 0.3 + energy * 0.2,
                            [("scene_tea_hot", None), ("life_tea_cool", 4.0),
                             ("life_tea_sip", 3.0), ("scene_tea_relax", None)]))
    elif clip in ("life_comic_open", "life_comic_turn"):
        # Notes and maps keep their own objects. Being tired can simply mean
        # putting a bookmark in, without pretending to be wide awake again.
        close = 0.8 if sleepy or energy < 0.5 else 0.25
        options = [(1 - close, [_one_pass(actions, "life_comic_amused")]),
                   (close, [_one_pass(actions, "life_bookmark_place")])]
    elif clip == "dragon_treasure_polish":
        # The same gem is quietly admired or offered, without a coin/chest swap.
        options = [(0.6, []), (0.4, [("dragon_treasure_share", None)])]
    playable = [(weight, beats) for weight, beats in options
                if all(name == clip or name in actions for name, _ in beats)]
    if not playable:
        return main
    return main + _choose_ending(rng, playable, recent_clips, empty_cue=clip)


SEATED_POSTURES = frozenset({"sit", "lie"})
POSTURE_PREFERENCE = 3.0


def _matches(actions, entry, prefer_posture):
    """Does this group start in the preferred posture? Entries are clip names or (clip, duration) branches."""
    head = entry[0]
    if isinstance(head, (list, tuple)):
        head = head[0][0]
    seated = actions.get(head, {}).get("posture") in SEATED_POSTURES
    return seated == (prefer_posture in SEATED_POSTURES)


def _pick_family(rng, families, groups, actions, prefer_posture):
    if prefer_posture is None:
        return rng.choice(families)
    weights = [POSTURE_PREFERENCE if any(_matches(actions, [entry], prefer_posture) for entry in groups[family])
               else 1.0 for family in families]
    return rng.choices(families, weights=weights)[0]


def choose_routine(rng, actions, recent_families=(), *, mode="rest", quiet=False,
                   mood=0.0, energy=1.0, sleepy=False, recent_clips=(), allow_furniture=True,
                   allow_food=True, prefer_posture=None):
    """Return (family, [(clip, duration), ...]), or None when no clip fits.

    prefer_posture ("sit" / "lie" / "stand") makes routines that start in that posture more
    likely, so a settled spell does not stand up for one beat and sit down again. None keeps
    the plain uniform choice.

    mode is 'rest' (a long stationary activity) or 'story' (ordered beats).
    Missing story beats disqualify that story. Non-loop clips use duration None
    for one pass; loops in stories run one cycle; long-stay loops run 45–90s.
    Recent families are avoided when possible. The caller owns history, posture
    transitions, movement restrictions and interruption. Low mood uses its own
    quiet 20–40s stay in either mode, with adopted breathing loops when available.
    """
    if mode not in ("rest", "story"):
        raise ValueError("mode must be 'rest' or 'story'")
    if mood <= -0.3:
        # Low mood is the backdrop for this whole stay, not one optional scene
        # in the same bag as cheerful instruments, games and magic.
        names = [name for name in ("mood_pout", "mood_look_away", "mood_tail_hug",
                                   "daily_low_tail_comfort", "mood_wing_bridle", "mood_tail_flick")
                 if name in actions]
        if not names:
            return None
        fresh = [name for name in names if name not in recent_clips]
        name, seconds = rng.choice(fresh or names), rng.uniform(20, 40)
        stay = MOOD_HOLDS.get(name)
        beats = [(name, None), (stay, seconds)] if stay in actions else [(name, seconds)]
        return "mood:low", beats
    if mode == "story":
        groups = {}
        for family, branches in EPISODES.items():
            if family in ("chair", "sofa") and not allow_furniture:
                continue
            if quiet and family not in QUIET_EPISODES:
                continue
            if family == "sweet" and not allow_food:
                continue
            if family == "sleepy_read" and not sleepy:
                continue
            if family == "tired_game" and not (sleepy or energy < 0.5):
                continue
            if family == "joy" and mood < 0.2:
                continue
            if family == "low" and mood > -0.2:
                continue
            adopted = [beats for beats in branches if all(name in actions for name, _ in beats)]
            if adopted:
                groups["scene:" + family] = adopted
        # The story slot is already rate-limited by the brain. Do not dilute it
        # with procedural prop changes when complete episodes are available.
        if not groups:
            groups = {family: names for family, names in STORIES.items()
                      if (not quiet or family in QUIET_STORIES) and all(name in actions for name in names)}
            story_clips = {name for names in STORIES.values() for name in names}
            for name, spec in curated_actions(actions).items():
                roles = QUIET_ROLES if quiet else AMBIENT_ROLES
                if (name not in story_clips and spec.get("role") in roles
                        and (allow_food or spec.get("role") not in ("eat", "snack"))
                        and spec.get("posture") != "air" and not spec.get("loop")):
                    groups.setdefault("once:" + spec["family"], []).append(name)
    else:
        groups = {}
        for name, spec in curated_actions(actions).items():
            if spec.get("role") not in (QUIET_ROLES if quiet else AMBIENT_ROLES) or spec.get("posture") == "air":
                continue
            if not allow_food and spec.get("role") in ("eat", "snack"):
                continue
            # A one-shot cannot provide sustained accompaniment.
            if not spec.get("loop"):
                continue
            groups.setdefault("ambient:" + spec["family"], []).append(name)
        # Pulling out a chair or the sofa is an occasion, about once in half an hour, not every other rest.
        for family in ("chair", "sofa") if allow_furniture and rng.random() < 0.2 else ():
            adopted = [beats for beats in EPISODES[family] if all(name in actions for name, _ in beats)]
            if adopted:
                groups["home:" + family] = adopted
    if not groups:
        return None
    recent = set(recent_families)
    for family in recent_families:
        if family.startswith(("scene:", "home:")):
            key = family.split(":", 1)[1]
            recent.update(("scene:" + key, "home:" + key))
    fresh = [family for family in groups if family not in recent]
    candidates = fresh or list(groups)
    scenes = [name for name in candidates if name.startswith(("scene:", "home:"))]
    # Whole scenes are the occasional treat between quieter activities, not every other pick.
    family = _pick_family(rng, scenes if scenes and rng.random() < 0.35 else candidates,
                          groups, actions, prefer_posture)
    if family.startswith(("scene:", "home:")):
        branches = groups[family]
        if family == "scene:fire":
            failure = 0.2 + max(0.0, mood) * 0.3 + max(0.0, 0.4 - energy) * 0.25
            failures = [branch for branch in branches if any(name == "scene_fire_overdo" for name, _ in branch)]
            successes = [branch for branch in branches if branch not in failures]
            options = [(failure / len(failures), branch) for branch in failures]
            options += [((1 - failure) / len(successes), branch) for branch in successes]
        else:
            options = [(1.0, branch) for branch in branches]
        branch = _choose_ending(rng, options, recent_clips)
        pose = entering_rest(branch, actions)
        if pose:
            branch = tuple(beat for beat in branch if beat[0] != pose["exit"])
        return family, [(name, rng.uniform(*duration) if isinstance(duration, tuple) else duration)
                        for name, duration in branch]
    if mode == "rest":
        names = groups[family]
        if prefer_posture is not None:
            names = [name for name in names if _matches(actions, [name], prefer_posture)] or names
        return family, [(rng.choice(names), rng.uniform(45, 90))]
    beats = []
    names = (rng.choice(groups[family]),) if family.startswith("once:") else groups[family]
    for name in names:
        beats.append(_one_pass(actions, name))
    return family, beats
