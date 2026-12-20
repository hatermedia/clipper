//! Separate observation from selection. A language model's confidence often
//! saturates at 100, including on menus. Require evidence for the event type.
use crate::{
    ai::{Reaction, Reading},
    model::{Clip, Detection, Line, Media},
    signals::{Tick, Track},
};
use std::path::Path;

fn has(text: &str, phrases: &[&str]) -> bool {
    phrases.iter().any(|s| text.contains(s))
}

fn words(value: &str) -> String {
    let mut result = String::from(" ");
    for word in value
        .split(|c: char| !c.is_alphanumeric())
        .filter(|w| !w.is_empty())
    {
        result.push_str(&word.to_lowercase());
        result.push(' ');
    }
    result
}

/// Return a conservative label rather than presenting free-form output as an
/// established game result. The original proof is visible in the inspector.
pub fn supported_event(reading: &Reading, motion: f32) -> Option<&'static str> {
    let proof = words(&reading.evidence);
    if reading.frame == 0
        || reading.frame > 6
        || reading.confidence < 45
        || proof.len() < 3
        // Some small models simply repeat the schema field as evidence, even
        // during replays. Require a result ("ROUND WON") or an actor here.
        || matches!(proof.trim(), "round win" | "round loss")
        || has(
            &proof,
            &[
                " replay ",
                " spectating ",
                " menu ",
                " loading ",
                " press to ",
                " click to ",
                " waiting for ",
                " match starting ",
                " match begins ",
                " choose loadout ",
                " no goal ",
                " no event ",
                " no visible ",
                " no clear ",
                " no evidence ",
                " no save ",
                " not ",
                " hasn t ",
                " didn t ",
                " isn t ",
                " doesn t ",
                " without ",
                " no round ",
                " no match ",
                " no victory ",
                " no win ",
                " no kill ",
                " no elimination ",
                " no objective ",
                " no result ",
                " failed attempt ",
                " attempt to ",
                " unable to ",
                " appears to ",
                " might be ",
                " unclear ",
                " possibly ",
                " could be ",
                " indicating ",
                " suggests ",
                " you killed an enemy ",
                " you killed the enemy ",
                " you eliminated an enemy ",
                " you eliminated the enemy ",
                " you killed a player ",
                " you fragged an enemy ",
                " you killed someone ",
            ],
        )
    {
        return None;
    }
    // Result messages are short. A model will sometimes provide an entire
    // interpretation of an unchanged timer, a failed jump or a scoreboard.
    // That description is useful for an action, but cannot prove an outcome.
    if reading.kind != "play"
        && (proof.split_whitespace().count() > 16
            || has(
                &proof,
                &[" timer ", " countdown ", " scoreboard ", " health bar "],
            ))
    {
        return None;
    }
    let label = match reading.kind.as_str() {
        "round_win"
            if has(
                &proof,
                &[
                    " won ",
                    " winner ",
                    " victory ",
                    " round win ",
                    " match win ",
                    " wins ",
                    " you win the round ",
                    " clutch ",
                    " defused ",
                    " champion ",
                ],
            ) =>
        {
            "Round won"
        }
        "round_loss"
            if has(
                &proof,
                &[" lost ", " defeat ", " failed ", " loss ", " defeated "],
            ) =>
        {
            "Round lost"
        }
        "goal"
            if has(
                &proof,
                &[
                    " scored ",
                    " goal explosion ",
                    " goal 100 ",
                    " into the net ",
                    " crosses the goal line ",
                    " goal scored ",
                    " scores a goal ",
                ],
            ) || (proof.trim() == "goal"
                || reading.evidence.to_lowercase().contains("goal!")) =>
        {
            "Goal"
        }
        "save"
            if has(
                &proof,
                &[
                    " epic save ",
                    " save made ",
                    " saved the shot ",
                    " blocked shot ",
                    " save 50 ",
                    " save 75 ",
                    " save 100 ",
                ],
            ) =>
        {
            "Save"
        }
        "save" if proof.trim() == "save" || proof.starts_with(" save banner ") => "Save",
        "elimination" | "play"
            if has(
                &proof,
                &[
                    " you fragged ",
                    " you eliminated ",
                    " you killed ",
                    " you knocked out ",
                    " enemy eliminated ",
                    " elimination confirmed ",
                ],
            ) && !has(
                &proof,
                &[
                    " killed by ",
                    " fragged by ",
                    " eliminated by ",
                    " yourself ",
                ],
            ) =>
        {
            "Elimination"
        }
        "objective"
            if has(
                &proof,
                &[
                    " captured ",
                    " secured ",
                    " completed ",
                    " complete ",
                    " flag taken ",
                    " planted ",
                    " defused ",
                    " destroyed ",
                    " checkpoint reached ",
                    " objective achieved ",
                    " all coins collected ",
                ],
            ) =>
        {
            "Objective"
        }
        "multikill"
            if has(
                &proof,
                &[
                    " double kill ",
                    " triple kill ",
                    " quad kill ",
                    " quadra kill ",
                    " penta kill ",
                    " pentakill ",
                    " multikill ",
                    " multi kill ",
                    " ace ",
                    " 2 kills ",
                    " 3 kills ",
                    " 4 kills ",
                    " 5 kills ",
                    " two kills ",
                    " three kills ",
                    " kill streak ",
                    " killing spree ",
                    " killstreak ",
                ],
            ) =>
        {
            "Multi-kill"
        }
        "play"
            if motion >= 0.28
                && has(
                    &proof,
                    &[
                        " flip ",
                        " aerial ",
                        " headshot ",
                        " dodge ",
                        " dodges ",
                        " intercepts ",
                        " explosion ",
                        " demolishes ",
                        " collision ",
                        " dodged ",
                        " clutch ",
                        " trick shot ",
                        " knocked out ",
                        " knockdown ",
                        " eliminated ",
                        " overtakes ",
                        " crashes ",
                        " jumps over ",
                        " wall ride ",
                    ],
                ) =>
        {
            "Action play"
        }
        _ => return None,
    };
    Some(label)
}

pub(crate) struct Candidate {
    pub peak: f64,
    pub score: u8,
    pub reason: String,
    pub evidence: String,
    pub engine: String,
    pub signal: Tick,
    /// Optional spoken exchange to preserve in addition to fixed padding.
    pub spoken: Option<(f64, f64)>,
}

pub(crate) fn quick(track: &Track, settings: &Detection) -> Vec<Candidate> {
    let gap = (settings.before + settings.after).clamp(2., 60.) * 0.75;
    track
        .peaks(settings.sensitivity, settings.limit * 3, gap)
        .into_iter()
        .map(|i| {
            let signal = track.ticks[i];
            Candidate {
                peak: track.time(i),
                score: (signal.strength() * 100.).round() as u8,
                reason: signal.why().to_owned(),
                evidence: format!(
                    "Audio {:.0}%  /  Motion {:.0}% relative to this recording",
                    signal.audio * 100.,
                    signal.motion * 100.
                ),
                engine: "Quick scan".into(),
                signal,
                spoken: None,
            }
        })
        .collect()
}

pub(crate) fn visual(
    reading: Reading,
    window: (f64, f64),
    track: &Track,
    settings: &Detection,
    engine: &str,
) -> Option<Candidate> {
    let step = (window.1 - window.0) / 6.;
    // fps:round=up picks frames at the start of each time bin.
    let peak = (window.0 + step * f64::from(reading.frame.saturating_sub(1))).min(track.duration);
    let signal = track.near(peak, step.max(1.));
    let label = supported_event(&reading, signal.motion)?;
    let score = (0.72 * reading.confidence as f32 + 17. * signal.strength() + 10.)
        .round()
        .min(99.) as u8;
    if score < 78_u8.saturating_sub(settings.sensitivity / 2) {
        return None;
    }
    Some(Candidate {
        peak,
        score,
        reason: label.into(),
        evidence: reading.evidence,
        engine: engine.into(),
        signal,
        spoken: None,
    })
}

pub(crate) fn social(lines: &[Line], track: &Track, focus: &str) -> Vec<Candidate> {
    let focus = words(focus);
    let mut candidates = Vec::new();
    for line in lines {
        let text = words(&line.text);
        let requested = focus.len() > 2 && text.contains(&focus);
        let reaction = has(
            &text,
            &[
                " no way ",
                " oh my god ",
                " did you see ",
                " that was insane ",
                " clip that ",
                " clip it ",
                " how did ",
                " i can t believe ",
                " are you kidding ",
                " what a save ",
                " are you serious ",
                " let s go ",
                " unbelievable ",
                " that was close ",
                " oh wow ",
                " what the hell ",
                " what just happened ",
            ],
        );
        if !requested && !reaction {
            continue;
        }
        let peak = line.start.midpoint(line.end);
        let signal = track.near(peak, (line.end - line.start).min(8.) / 2. + 0.5);
        if !requested && signal.audio < 0.34 {
            continue;
        }
        candidates.push(Candidate {
            peak,
            score: if requested {
                96
            } else {
                (62. + 24. * signal.audio) as u8
            },
            reason: if requested {
                "Speech match"
            } else {
                "Spoken reaction"
            }
            .into(),
            evidence: line.text.clone(),
            engine: "Whisper".into(),
            signal,
            spoken: Some((line.start, line.end)),
        });
    }
    candidates
}

pub(crate) fn corroborate(clip: &mut Clip, reaction: Reaction) {
    if reaction.reaction == "none" {
        return;
    }
    let quote = words(&reaction.words);
    let text = words(
        &clip
            .transcript
            .iter()
            .map(|l| l.text.as_str())
            .collect::<Vec<_>>()
            .join(" "),
    );
    let agrees = quote
        .split_whitespace()
        .filter(|w| w.len() > 2)
        .any(|w| text.split_whitespace().any(|s| s == w));
    if !agrees && clip.audio < 0.65 {
        return;
    }
    let tag = match reaction.reaction.as_str() {
        "laugh" => "Laughter",
        "shout" => "Shouting",
        "surprise" => "Surprised voice",
        _ => return,
    };
    clip.evidence.push_str(&format!(" / {tag} near the peak"));
    clip.score = clip.score.saturating_add(4).min(100);
}

pub(crate) fn select(
    mut candidates: Vec<Candidate>,
    source: &Path,
    info: &Media,
    settings: &Detection,
    track: &Track,
    lines: &[Line],
) -> Vec<Clip> {
    candidates.sort_by(|a, b| {
        b.score
            .cmp(&a.score)
            .then_with(|| a.peak.total_cmp(&b.peak))
    });
    let mut kept: Vec<Clip> = Vec::new();
    for candidate in candidates {
        let peak = candidate.peak.clamp(0., info.duration);
        let mut start = (peak - settings.before).max(0.);
        let mut end = (peak + settings.after).min(info.duration);
        if let Some((from, to)) = candidate.spoken {
            start = start.min((from - 0.35).max(0.));
            end = end.max((to + 0.4).min(info.duration));
        }
        if end - start < 0.1 {
            start = (peak - 0.5).max(0.);
            end = (peak + 0.5).min(info.duration);
        }
        // An earlier sound can be a highlight if the cut also has picture.
        // Do not use a slot for a range that cannot be exported as video.
        if end <= info.first_picture() {
            continue;
        }
        let duplicate = kept.iter().any(|other| {
            let overlap = end.min(other.end) - start.max(other.start);
            (peak - other.peak).abs() < 1.5 || overlap > (end - start).min(other.duration()) * 0.42
        });
        if duplicate {
            continue;
        }
        let (focus_x, focus_path) = track.focus(start, end);
        kept.push(Clip {
            source: source.to_owned(),
            media: info.clone(),
            start,
            end,
            peak,
            score: candidate.score,
            reason: candidate.reason,
            evidence: candidate.evidence,
            engine: candidate.engine,
            audio: candidate.signal.audio,
            motion: candidate.signal.motion,
            focus_x,
            focus_path,
            transcript: lines
                .iter()
                .filter(|l| l.end > start && l.start < end)
                .cloned()
                .collect(),
            keep: true,
            ..Default::default()
        });
        if kept.len() >= settings.limit {
            break;
        }
    }
    kept.sort_by(|a, b| a.start.total_cmp(&b.start));
    kept
}

#[cfg(test)]
mod tests {
    use super::*;

    fn reply(kind: &str, evidence: &str) -> Reading {
        Reading {
            kind: kind.into(),
            evidence: evidence.into(),
            confidence: 100,
            frame: 3,
        }
    }
    #[test]
    fn rejects_status_messages_misclassified_with_high_confidence() {
        for (kind, evidence) in [
            ("objective", "MATCH POINT"),
            ("round_win", "REPLAY 100"),
            ("objective", "OVERTIME banner"),
            ("play", "MATCH STARTING"),
            ("goal", "Ball in front of the net"),
            ("round_win", "Ball cam boost drops 100 to 78"),
            ("play", "Press to continue"),
            (
                "round_win",
                "Timer at 50:00 with score 76-20, indicating a round win",
            ),
            ("round_win", "Scoreboard shows victory at 99 to 12"),
            ("round_win", "Round 1 - 1st place alone is not victory"),
            ("round_win", "No victory yet"),
            ("round_win", "Round Win"),
            ("round_win", "ROUND_WIN"),
            ("round_win", "Win the round"),
            ("round_loss", "round_loss"),
            ("round_win", "Blue hasn't won the match"),
            ("round_win", "Race ends without a winner"),
            ("round_loss", "No round lost"),
            ("goal", "Orange didn't score a goal!"),
            ("objective", "No objective completed"),
            ("objective", "Objective not completed"),
            ("elimination", "You killed an enemy"),
            ("play", "You eliminated the enemy"),
            ("play", "You killed a player with a headshot"),
            ("save", "A failed attempt at a save or objective"),
            ("save", "The player jumps down to try to save the game"),
            ("save", "Save game"),
            ("round_loss", "You eliminated Skelebot"),
            ("elimination", "Fragged by Sorceress"),
            ("elimination", "You fragged yourself"),
            ("objective", "Damage taken"),
            ("objective", "Secure the objective"),
        ] {
            assert!(
                supported_event(&reply(kind, evidence), 1.).is_none(),
                "{evidence}"
            );
        }
        assert_eq!(
            supported_event(&reply("goal", "BLUE SCORED!"), 0.),
            Some("Goal")
        );
        assert_eq!(
            supported_event(&reply("round_win", "Round WON"), 0.),
            Some("Round won")
        );
        assert_eq!(
            supported_event(&reply("round_win", "Round win: Blue"), 0.),
            Some("Round won")
        );
        assert_eq!(
            supported_event(&reply("multikill", "Triple Kill"), 0.),
            Some("Multi-kill")
        );
        for text in ["Save", "SAVE +50", "Epic save!"] {
            assert_eq!(supported_event(&reply("save", text), 0.), Some("Save"));
        }
        for text in [
            "You fragged Skelebot 1st place with 10",
            "You eliminated Bob",
            "You killed Nova",
        ] {
            assert_eq!(
                supported_event(&reply("elimination", text), 0.),
                Some("Elimination")
            );
        }
    }
    #[test]
    fn padding_suppresses_overlap_and_cuts_never_pass_eof() {
        let settings = Detection::default();
        let track = Track {
            ticks: vec![Tick::default(); 100],
            duration: 50.,
        };
        let candidates = [(0., 65), (12., 80), (13., 90), (49., 85)]
            .into_iter()
            .map(|(peak, score)| Candidate {
                peak,
                score,
                reason: String::new(),
                evidence: String::new(),
                engine: String::new(),
                signal: Tick::default(),
                spoken: None,
            })
            .collect();
        let clips = select(
            candidates,
            Path::new("game.mp4"),
            &Media {
                duration: 50.,
                ..Default::default()
            },
            &settings,
            &track,
            &[],
        );
        assert_eq!(clips.len(), 3);
        assert_eq!(clips[0].start, 0.);
        assert_eq!(clips[1].peak, 13.);
        assert_eq!(clips[2].end, 50.);
        assert!(clips.iter().all(|c| c.keep && c.validate().is_ok()));
    }
    #[test]
    fn a_sound_before_the_first_picture_needs_a_visible_cut() {
        let settings = Detection {
            before: 1.,
            after: 2.,
            limit: 1,
            ..Default::default()
        };
        let media = Media {
            duration: 20.,
            video_start: Some(10.),
            ..Default::default()
        };
        let mut track = Track {
            ticks: vec![Tick::default(); 40],
            duration: media.duration,
        };
        track.ticks[3].audio = 1.;
        track.ticks[18].audio = 0.9;
        let clips = select(
            quick(&track, &settings),
            Path::new("game.mp4"),
            &media,
            &settings,
            &track,
            &[],
        );
        assert_eq!(clips.len(), 1);
        assert_eq!((clips[0].peak, clips[0].end), (9.25, 11.25));
    }
    #[test]
    fn speech_and_ears_need_support() {
        let lines = vec![Line {
            start: 2.,
            end: 4.,
            text: "Hey, clip that!".into(),
        }];
        let track = Track {
            ticks: vec![Tick::default(); 10],
            duration: 5.,
        };
        assert!(social(&lines, &track, "").is_empty());
        assert_eq!(social(&lines, &track, "clip that").len(), 1);
        let mut clip = Clip {
            transcript: lines,
            ..Default::default()
        };
        corroborate(
            &mut clip,
            Reaction {
                reaction: "shout".into(),
                words: "random words".into(),
            },
        );
        assert_eq!(clip.score, 0);
        corroborate(
            &mut clip,
            Reaction {
                reaction: "shout".into(),
                words: "Clip that".into(),
            },
        );
        assert_eq!(clip.score, 4);
        clip.score = 100;
        corroborate(
            &mut clip,
            Reaction {
                reaction: "surprise".into(),
                words: "Clip that".into(),
            },
        );
        assert_eq!(clip.score, 100);
    }
}
