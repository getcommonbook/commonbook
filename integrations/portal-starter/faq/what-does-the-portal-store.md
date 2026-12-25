---
question: What does this portal store about me?
order: 4
# Adapt: name who to ask for deletion.
# Adapt: change "30 days" when COMMONBOOK_SEARCH_RETENTION_DAYS is not 30 on your server (0 keeps the texts forever).
# Adapt: leave out the two paragraphs about the hook when nobody in your organisation uses Claude Code with it.
---
When you sign in, Commonbook records your account's identifier at the identity provider, your name and e-mail
address as the provider gives them, and when you signed in. When you confirm a guideline, it stores which guideline,
the version of its text and the time, with your record. That is the evidence that you confirmed it, and administrators of this portal can see who has and who has not
confirmed each guideline.

Searches in this portal are not stored. The searches your assistant makes in Commonbook are: the search text, the
time and the name of your assistant's token, for 30 days. When your assistant reports what it reused or built, that
report holds the search text too and is not deleted automatically. Commonbook also counts per day and token which
shared skills and MCP servers your assistant fetched, for 30 days.

The optional Claude Code hook sends the first 1000 characters of each task prompt of four words or more, without
fenced code blocks, to Commonbook, which stores them in the same way for 30 days. Passwords and other secrets are not
filtered out, so never put them in a prompt.

The hook also reports which suggested items it showed you and which of them your assistant used (how soon, and with what
kind of tool), with a code for the session but no text; that is kept for 30 days too. It also reports when you or your
assistant start an installed copy of a shared skill, with only the name of that skill, and Commonbook counts that per
day for 30 days. Commonbook keeps the latest version of the hook that you ran and when. About once a week the hook asks
your assistant to compare your own skills with Commonbook: that sends their names, folder names and descriptions, which
are not stored.

Ask the AI platform team if you want to see or delete what is stored: removing your record
removes your confirmations too. What your assistant and the hook send is stored per token, not with your
record, so it is not removed with it.
