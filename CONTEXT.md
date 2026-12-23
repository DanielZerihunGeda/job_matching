# Job Matching

Candidates submit CVs through a Telegram bot and become structured profiles in a
candidate graph. Recruiters submit job descriptions; qualifying candidates are
notified directly. This file is the shared vocabulary for that domain.

## Language

**Candidate**:
A person who has submitted a CV through the bot and has a resolved profile in the
candidate graph. Reachable by direct message because they initiated contact.
_Avoid_: Applicant, user, jobseeker

**Recruiter**:
A person approved to submit job descriptions and view candidate profiles.
Distinct from Candidate by role, not by identity — one person may be both.
_Avoid_: Employer, client, hirer

**Recruiter Approval**:
The administrative act that turns an applicant into a Recruiter. The sole gate on
triggering a Job Alert and on seeing Candidate contact details, whichever door a
Job Description arrives through.
_Avoid_: Verification, whitelisting, onboarding

**Job Description**:
The text describing an open position, as authored by a Recruiter. The only kind
of input that may cause Candidates to be notified.
_Avoid_: Job post, JD listing, vacancy text

**Candidate Match**:
One Candidate's score against one Job Description, with the per-signal evidence
that produced it. A ranking artifact shown to a Recruiter.
_Avoid_: Result, hit, recommendation

**Job Alert**:
The notification of a single Job Description to every Candidate who qualifies for
it. Triggered only by a Job Description — never by a Candidate Search.
_Avoid_: Broadcast, blast, campaign, notification

**Alert Delivery**:
One Job Alert addressed to one Candidate. The unit of dispatch, retry, and
"why did I receive this?".
_Avoid_: Message, send, DM

**Candidate Search**:
A Recruiter's ad-hoc query for Candidates, expressed as free text. Read-only and
silent: it never reaches a Candidate.
_Avoid_: Keyword search, lookup, browse

**Qualifying**:
Scoring at or above the threshold for a given Job Description. Every qualifying
Candidate is notified; volume is never traded against fit.
_Avoid_: Eligible, shortlisted, selected

**Unreachable**:
A Candidate whose profile exists but who cannot receive an Alert Delivery —
because they blocked the bot or never initiated contact with it.
_Avoid_: Bounced, inactive, unsubscribed

**Criterion**:
One thing the input text asks for in a Candidate, quoted from that text: a skill, a
role, a place, a number of years, or a kind of work. Text with no Criterion cannot be
searched.
_Avoid_: Filter, keyword

**Provisional Plan**:
A search plan in which a mandatory requirement could not be resolved. Acceptable
to show a Recruiter, never a basis for a Job Alert.
_Avoid_: Partial match, incomplete result, half-baked
