# ADR 0002: Approved recruiters see full candidate profiles

Status: accepted

Recruiters who pass Recruiter Approval see a candidate's full profile, including
name, email, and phone, rather than an anonymised card with contact details
brokered per request. Approval is the control: access is gated at the person, not
metered per profile.

The rejected alternative was an anonymised profile card — headline, skills,
tenure, location, match rationale — with the candidate consenting to release
contact details each time a recruiter expressed interest. That limits the blast
radius of a compromised or bad-faith recruiter account to profiles rather than a
contact database, but it adds a consent round-trip to every hiring conversation
and makes the product markedly slower to use for the audience it is meant to
serve.

Two consequences make the choice defensible and must not be dropped. Candidates
acknowledge before uploading a CV that approved recruiters will see their full
profile, so disclosure is knowing rather than inferred from having used the bot.
And every view of a candidate's contact details is audited against the recruiter
who made it, so revoking a recruiter answers what they took. Contact details that
have been seen cannot be unseen, which is what makes this decision expensive to
reverse: relaxing an anonymised model later is easy, retracting disclosure is not.
