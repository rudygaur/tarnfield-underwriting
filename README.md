# Tarnfield submissions

Brokers email insurance submissions to a shared inbox. Four AI agents do the first read. A person makes every decision.

There are two versions, on one site and with the same logins:

| | First version | Full version |
|---|---|---|
| **Open it** | https://tarnfield-underwriting-weld.vercel.app | https://tarnfield-underwriting-weld.vercel.app/full |
| Four agents, phishing checks, roles, limits, policy system | yes | yes |
| Appetite guide | 12 clauses | 143 clauses, including 80 types of business |
| One history for each business, matched by tax ID | | yes |
| Samples | 13 | 15 |
| References | `TCI-1001` | `TCF-1001` |

**If you only open one, open the full version.** The first version stays as it was, to show the smallest thing that does the job. Each has its own tables, so nothing you do in one changes the other.

More to read: [technical document](docs/Tarnfield-Technical-Document.pdf), [functional document](docs/Tarnfield-Functional-Document.pdf), [demo script](docs/Tarnfield-Demo-Script.pdf).

## Logins

| Role | Email | Password | What this person sees |
|---|---|---|---|
| Underwriting assistant | `maya.okafor@tarnfield.example` | `quarry-harbor-338` | New submissions, held email, passing work on |
| Underwriter, up to $10 million | `tom.reyes@tarnfield.example` | `meadow-saddle-783` | Files passed to Tom |
| Underwriter, up to $25 million | `elena.marsh@tarnfield.example` | `anchor-willow-229` | Files passed to Elena |
| Higher authority | `victor.hale@tarnfield.example` | `lantern-falcon-899` | Referred files, insights, records, agent tests |
| Super user | `sam.whitlock@tarnfield.example` | `granite-orchard-787` | People, limits, guide, samples. Cannot decide |

These are shared demo logins for made-up people, so they are public on purpose. Their passwords cannot be changed. The super user can add more people, each with a role, a password and, for underwriters, a limit.

Tarnfield Commercial Insurance, its people, its brokers and every submission here are invented.

## Try it in five minutes

Steps 1 to 7 work in both versions. Steps 8 and 9 need the full version.

1. The samples are normally loaded already. If the list is empty, sign in as **Sam Whitlock** (super user) and load them under **Admin**. They go through the real agents, so give them a few minutes. Keep a page open: the work runs while someone is signed in.
2. Sign in as **Maya Okafor** (underwriting assistant). Open **Coppergate Properties**: the application and the schedule disagree by $3.7 million, and a request to the broker is drafted. Select any source to see it marked in the document.
3. Open **Held email** to see two phishing emails that no agent was allowed to open.
4. Two brokers sent **Larkfield Precision Components**, so both files are paused. Open one, compare them side by side and choose which broker to work with. The other file is closed but stays on record.
5. Open **Marlowe Tile Supply**: the application is a Word file, and the claims history was only shared as a Google Drive link. The agents say so instead of opening the link.
6. Pass the **Larkfield** file you kept to **Tom Reyes** and **Delmont Cold Storage** to **Elena Marsh**. Sign in as each of them and decide. Elena cannot approve Delmont, because $40.3 million is above her limit, so she refers it to **Victor Hale**.
7. Look at the **Policy system** (a separate page), then **Insights**, **Records** and **Agent tests** as Victor.
8. In the full version, open **Brightwater Millwork**. The name is new, but the tax ID belongs to a business Tarnfield declined in 2024 under another name, and the new loss runs leave out a fire we already know about. **Business history** shows everything in one place.
9. Open **Copper Lantern Taverns**. Nothing in it is excluded, but the fuller guide refers bars that earn more than 30% from alcohol. **Guide** lists every clause.

## How it works

```mermaid
flowchart LR
  A[Email arrives] --> B{Phishing checks<br/>code, then Security agent}
  B -- any doubt --> H[Held for a person]
  B -- clear --> C[Reader agent]
  C <--> V[Code checks every quote]
  C --> D[Analyst agent]
  D <--> T[Coded rules, policy system,<br/>earlier submissions]
  D --> E[Reviewer agent]
  E -- challenge --> D
  E --> F[Assistant]
  F -- asks --> K[Broker]
  F --> G[Underwriter]
  G -- above limit --> I[Higher authority]
  G --> P[(Policy system)]
  I --> P
```

| Agent | Job | What keeps it honest |
|---|---|---|
| **Security** | Decides if an email is safe to pass on. Sees the text, headers, links and attachment names, never the attachments. | It can only add a reason to hold. It cannot clear what the coded checks caught. |
| **Reader** | Turns the documents, including scans, into one record. | Every value needs a page and an exact quote. Code looks for the quote on that page and the number inside the quote, and sends mistakes back. |
| **Analyst** | Uses tools (coded rules, policy system, earlier submissions, re-reading pages), argues both sides and recommends quote, decline, refer or ask the broker. | It cannot finish without using the tools, and cannot recommend something the rules forbid. |
| **Reviewer** | Reads the documents again, starting on a different model, and tries to prove the Analyst wrong. | A challenge sends the work back once. The person sees the challenge either way. |

Adding up values, dates, limits, exclusions and authority is plain code (`app/rules.py`), because those must give the same answer every time. The agents do the reading and the judgement.

### Who can do what

| | Assistant | Underwriter | Higher authority | Super user |
|---|---|---|---|---|
| Read a submission and its record | yes | yes | yes | yes |
| Correct details, add files, ask the broker, pass on | yes | | | |
| Choose between two submissions for the same business | yes | on their own files | on referred files | |
| Open a closed submission again | yes | | | |
| Decide | | up to a personal limit | referred files only | **never** |
| Release a held email | if not critical | | | yes, including critical |
| See insights and records | | | yes | yes |
| Add people, set roles, limits and the guide | | | | yes |

The rules about who may decide, and up to what value, are checked three times: on the screen, in the server and in the database itself. The audit trail, decisions and guide versions can be added to but not edited: the database refuses it.

### Phishing

Checks run in this order, and **anything uncertain is held**, including when the Security agent fails.

1. **Sender:** SPF, DKIM and DMARC results; look-alike and disguised domains; staff or broker names on the wrong address; replies that go elsewhere; strangers using someone else's reference number (on Gmail and similar, only the same address may continue a conversation).
2. **Links:** text that hides the destination, look-alike or shortened links, bare number addresses.
3. **Request:** passwords, sign-in, bank details, payments, macros, hidden text.
4. **Attachments:** judged by content, not by name. Web pages, programs, archives, macros, scripts inside PDFs, Word files that load outside content and locked files are stopped.
5. **Security agent:** reads what the message is trying to make someone do.

Links to Google Drive, Dropbox, OneDrive and similar do not hold an email, but **no agent opens them**. The submission says "Files shared by link, not received yet" until someone asks the broker or adds the files by hand. Added files go through the same checks.

A second guard covers documents that pass: text that is hidden, or written to an AI ("ignore previous instructions"), is removed before any agent reads the file and shown to the person as a finding.

### The same business twice

Code compares every new submission with the earlier ones: tax ID first, then name, then address.

| What it finds | What happens |
|---|---|
| Another broker's open submission, or the same request sent twice | **Both are paused.** Nobody can approve a quote on either until a person chooses one. The other is closed with the reason, and can be opened again. |
| Same request, already quoted or declined | Flagged with that decision. A person has to settle it before a quote. |
| The same broker, with cover dates more than 90 days apart | Shown as another open request. Nothing is paused. |
| An earlier request that was decided, with cover dates more than 90 days apart | A returning business, not a duplicate. The earlier decision and reason are shown as history. |
| Only the address matches, or the tax IDs differ | "Possibly the same business", for a person to check. |

Brokers never learn about each other. A drafted request that hints at another broker is sent back to the agent, and a person's message that names one is refused.

### One history for each business (full version)

A federal tax ID stays the same when a business changes its name or its broker, so that is what the full version matches on. The **Businesses** page puts everything for one tax ID together: names used, brokers, earlier submissions, policies, decisions with their reasons, and claims from every source.

New files are compared with that history, by code:

| What it finds | What happens |
|---|---|
| A claim we know about is missing from the new loss runs, for years they say they cover | A stop: no quote until it is explained |
| The form says nothing was cancelled, but our own records show it | A stop: no quote until it is explained |
| We declined this business before | A check for the underwriter, with the reason given then |
| The tax ID is known under another name | A check for the underwriter |
| A message to the broker uses something only our history shows, such as the earlier name or decision | It is refused. The agent, or the person, has to ask openly instead |
| An agent accuses someone of deceiving us | It is sent back. It may say what differs and what would settle it |
| The file gives no tax ID | Nothing is matched. If the name fits a business we know, a person can link them and has to say how they know |

### The fuller appetite guide (full version)

| Section | Clauses | About |
|---|---|---|
| G | 12 | The first version's guide, unchanged |
| P | 24 | Property: roofs, sprinklers, cooking, storage, dust, wind, earthquake |
| L | 17 | Liability: subcontractors, alcohol, imports, new businesses |
| S | 10 | The submission: tax ID, signatures, repeated claims, fair treatment |
| C | 80 | Types of business, each marked Preferred, Accept, Refer or Decline |

Code checks what can be counted or looked up. The agents get the other clauses, but only the types of business that match the file, so that the guide does not drown the documents. The super user can change every number and every type of business. Each change makes a new version, and old decisions keep the version they were made with.

## Assumptions

Please challenge these. They are the decisions I would confirm with the client first.

**About the business**

1. "US commercial property and liability" means new business for mid-sized firms. Renewals, mid-term changes and claims handling are out of scope.
2. The appetite guide was not supplied, so I wrote one with 12 clauses, and a fuller one with 143 for the full version. The numbers in it (revenue range, value limits, excluded states and work, claims thresholds) are invented and can be changed on the Admin page. An underwriter at Tarnfield should replace all of it.
3. A complete submission is an application, a schedule of values and five years of loss runs valued within 90 days.
4. "Higher authority" is a senior person who decides what is above an underwriter's limit. The limits ($10 million and $25 million of total insured value) are invented.
5. Authority depends on total insured value only. A real scheme would also use the class of business, limits and catastrophe exposure.
6. If the schedule and the application disagree, the schedule sets the value used for authority until a person corrects it.
7. The agents never suggest a price, premium or terms. "Quote" means "worth quoting". Pricing stays in Tarnfield's own tools.
8. A super user runs the platform and cannot decide submissions, so nobody can change a limit and then use it.
9. The person who refers a submission cannot also decide it.
10. An underwriter sees the recommendation together with the evidence, both sides and any open points, and has to write a reason. A quote cannot be approved while a serious point is open.
11. The first broker to send a business is not automatically the right one, and neither is the one with the most complete file. Both files are paused and a person chooses. An assistant may choose while both files are still with the assistants. After that it is up to the underwriter.

**About the inbox and phishing**

12. The inbox is real. It uses a free Resend address, not Tarnfield's own mail server.
13. New senders are allowed through if everything else is clean, because brokers change and assessors may write from Gmail. Being unknown is shown, but does not hold an email by itself.
14. No filter catches everything. This one prefers to hold a good email over letting a bad one pass. It does not scan for viruses with an antivirus engine, which production would need.
15. A held email with a critical warning can be released only by the super user, with a written reason.
16. Emails to brokers are drafted by the agent, sent only when a person approves them, and only to the address that wrote in. Sample brokers have made-up addresses, so those messages are recorded and not sent. Without a verified domain, Resend may also refuse to deliver to other people's addresses. The screen says when that happens.

**About the policy system**

17. I had no access to the original system, so `/policy-system` is a stand-in with its own tables, API and key. The app only talks to it over HTTP. Connecting the real one means setting `POLICY_API_URL` and `POLICY_API_KEY`, and matching four fields.
18. The app looks up past policies there, creates a record when an assistant passes a submission on, and updates it after each decision. If the system is down, the work continues and the page offers "Send again".

**About AI, data and compliance**

19. The agents run on Google Gemini's free plan. **Google may use free-plan data to improve its products, so only invented data belongs here.** Real use needs a paid plan with a data agreement.
20. The free plan limits calls per minute and per day. The app then tries the next Gemini model, waits, and carries on. Submissions queue and nothing is lost.
21. Agent answers can vary between runs. That is why sources, totals, rules and authority are checked by code, and why there is an Agent tests page with answers written in advance.
22. Every decision keeps what the person saw, the guide version, their limit at that time, the models and the full agent steps. How long to keep records, and which state rules apply (for example those based on the NAIC model bulletin on AI), is for Tarnfield's Compliance team to confirm.
23. Agents are told not to use protected characteristics or stand-ins for them. The app does not yet test for unfair patterns across many decisions, which Compliance should ask for before real use.

**About this demo**

24. Sign-in is an email and a password, stored only as a salted scrypt hash, with a pause after eight wrong tries. Every page and action checks the person's role on the server. Real use would replace this with the company's single sign-on.
25. The demo logins are shared, so anyone who has them can use every role, including clearing the demo. There is a daily cap on agent runs.
26. Work moves forward while someone has the site open. Adding the optional Resend webhook lets it start without anyone there. A production version would use a job queue.
27. Files are kept in Postgres to keep the setup small. At real volumes they belong in file storage.
28. PDF, Word (.docx), Excel (.xlsx), CSV, text and picture files up to 8 MB each are accepted. Older Word and Excel files (.doc, .xls), zip files and files with macros or a password are held for a person.
29. Pictures inside a Word file are counted but not read. If a Word file is only a scan, the app asks for the original.
30. Requests for cover starting within 90 days of each other count as the same request. Files whose cover starts within 14 days are marked in the work list. Both numbers are mine.
31. The work list is ordered by the date the broker needs an answer, or by the cover start if they gave no date.

**About the full version**

32. A federal tax ID identifies one business. A group with several companies has several, and the app does not know they belong together.
33. If the file gives no tax ID, histories are never merged on the name alone. A person can link them.
34. What Tarnfield knew before this app (two businesses, with past policies, a decline and past claims) is sample data. Real use would import it from the policy and claims systems.
35. Two reports of a claim within seven days of each other are the same claim.
36. A type of business is recognised from words in the class code and the description. If nothing matches, an underwriter has to judge it.
37. Both versions read the same inbox, so a real email appears in both. A reply goes only to the version that asked.

## What I would do next

Single sign-on, antivirus scanning, a job queue, paid Gemini with a data agreement, a test set built from Tarnfield's own past submissions, monitoring for unfair patterns, and the real policy system.

## Run it yourself

Python 3.12+, [uv](https://docs.astral.sh/uv/) and Postgres.

```bash
cp .env.example .env                         # fill in DATABASE_URL and GOOGLE_GENERATIVE_AI_API_KEY
uv sync
uv run --env-file .env uvicorn app.main:app  # http://127.0.0.1:8000
```

Tables and starting data are created on first use. Without a Gemini key, `uv run python tests/run_scripted.py` runs the site with scripted agents.

```bash
uv run pytest        # needs a local Postgres: set TEST_DATABASE_SERVER if it is not on port 5544
uv run pyright
```

The tests use the real sample files, a real database and the real policy API. Only Gemini is scripted, so they check the system around the agents. The **Agent tests** page checks the agents themselves.

**Deploy on Vercel:** import the repository with the FastAPI preset, connect a Neon Postgres database, and add `GOOGLE_GENERATIVE_AI_API_KEY` and `RESEND_API_KEY`. Then enter the inbox address under Admin.

## Where things are

| File | What it does |
|---|---|
| `app/agents.py` | The four agents: instructions, tools, checked answers |
| `app/pipeline.py` | Moves emails and submissions through each stage, safely restartable |
| `app/phishing.py`, `app/rules.py` | Coded checks |
| `app/documents.py` | Reading files, checking quotes, finding hidden text |
| `app/actions.py` | What people can do, with permission checks |
| `app/schema.sql`, `app/schema_full.sql` | Tables, plus the rules the database itself enforces |
| `app/edition.py` | Decides which version a request belongs to |
| `app/history.py` | One history for each business (full version) |
| `app/guide_full.py`, `app/rules_full.py` | The fuller guide and its coded checks (full version) |
| `app/policy_system.py`, `app/policy.py` | The policy system stand-in, and the client that calls it |
| `samples/` | Fifteen invented submissions and their expected results |

## Database model

Postgres. The first version uses the schema `tarnfield`, the full version `tarnfield_full`. Both have the same tables, and the full version adds `businesses`, `past_records` and `past_claims`. Only the main columns are drawn. The exact definition is in `app/schema.sql` and `app/schema_full.sql`.

```mermaid
erDiagram
  businesses ||--o{ submissions : "tax ID"
  businesses ||--o{ past_records : has
  businesses ||--o{ past_claims : has
  emails ||--o| submissions : becomes
  emails ||--o{ documents : carries
  submissions ||--o{ documents : holds
  documents ||--o{ document_pages : "split into"
  submissions ||--o{ extracted_values : "read as"
  submissions ||--o{ locations : lists
  submissions ||--o{ claims : lists
  submissions ||--o{ findings : raises
  submissions ||--o{ recommendations : gets
  submissions ||--o{ broker_requests : needs
  submissions ||--o{ decisions : "ends in"
  submissions ||--o{ agent_runs : "worked on by"
  submissions ||--o{ audit_events : logs
  recommendations ||--o{ decisions : "seen for"
  guide_versions ||--o{ submissions : "judged by"
  users ||--o{ submissions : owns
  users ||--o{ decisions : makes
  users ||--o{ sessions : "signs in"
  users ||--o{ guide_versions : publishes
  businesses {
    int id PK
    text tax_id UK "9 digits"
    text name
  }
  past_records {
    int id PK
    int business_id FK
    date on_date
    text kind "submission, policy"
    text outcome
  }
  past_claims {
    int id PK
    int business_id FK
    date loss_date
    numeric amount
  }
  emails {
    int id PK
    text from_addr
    jsonb auth "SPF, DKIM, DMARC"
    text verdict "clear, held..."
    jsonb signals
  }
  submissions {
    int id PK
    text ref UK "TCF-1001"
    int email_id FK
    int business_id FK "full version"
    int owner_id FK
    int guide_version FK
    text status
    text stage
    numeric tiv "insured value"
  }
  documents {
    int id PK
    int email_id FK
    int submission_id FK
    text sha256
    bytea content
  }
  document_pages {
    int document_id PK,FK
    int page PK
    text text
  }
  extracted_values {
    int id PK
    int submission_id FK
    int document_id FK
    text field
    text value
    text quote
    text check_result
  }
  locations {
    int id PK
    int submission_id FK
    text address
    numeric building_value
  }
  claims {
    int id PK
    int submission_id FK
    text loss_date
    numeric paid
    numeric reserved
  }
  findings {
    int id PK
    int submission_id FK
    text source "rule or agent"
    text severity "stop, check, note"
    text clause
    int resolved_by FK
  }
  recommendations {
    int id PK
    int submission_id FK
    text outcome
    jsonb reasons_for
    jsonb reasons_against
  }
  broker_requests {
    int id PK
    int submission_id FK
    text status
    int approved_by FK
  }
  decisions {
    int id PK
    int submission_id FK
    int user_id FK
    int recommendation_id FK
    text outcome
    text reason
    numeric limit_at_time
    jsonb snapshot
  }
  agent_runs {
    int id PK
    int submission_id FK
    text agent
    text model
    jsonb steps
  }
  audit_events {
    bigint id PK
    int submission_id FK
    int user_id FK
    text action
  }
  guide_versions {
    int version PK
    jsonb rules
    jsonb clauses
    int published_by FK
  }
  users {
    int id PK
    text email UK
    text role
    numeric tiv_limit
  }
  sessions {
    text token_hash PK
    int user_id FK
  }
```

| Table | What it holds |
|---|---|
| **Who and what is allowed** | |
| `users` | People, their role, their limit and a salted password hash |
| `sessions` | Who is signed in. Only a hash of the token is kept |
| `login_failures` | Wrong passwords, used for the pause after eight tries |
| `brokers` | Known broker names and domains |
| `guide_versions` | Every version of the appetite guide: numbers and clauses. Append-only |
| `settings` | Small settings, such as the inbox address |
| **What came in** | |
| `emails` | Every message, its phishing signals and verdict, and who released it |
| `submissions` | One row for each request for cover: status, stage, value, owner |
| `documents` | The original files, with a fingerprint (SHA-256) |
| `document_pages` | The text of each page or sheet, used to check quotes |
| **What the agents did** | |
| `agent_runs` | Every run: model, prompt, each step, output and tokens |
| `extracted_values` | Each detail with its page, its quote and the result of the check |
| `locations`, `claims` | The rows of the schedule and of the loss runs, each with its source |
| `findings` | Points to settle, who raised them and how a person settled them |
| `recommendations` | What the agents suggest, with both sides |
| **What people did** | |
| `broker_requests` | Drafts, and what a person approved and sent |
| `decisions` | The outcome, the reason, the limit then and what the person saw. Append-only |
| `audit_events` | Everything that happened, by whom and when. Append-only |
| **One history for each business (full version only)** | |
| `businesses` | One row for each federal tax ID |
| `past_records` | Submissions and policies from before this app, and how they ended |
| `past_claims` | Claims Tarnfield already knew about |
| **Policy system stand-in (separate schema, reached only through its API)** | |
| `policy_system.policies` | Past and current policies |
| `policy_system.submissions` | The record created when a file is passed on, updated after each decision |
| `policy_system.api_log` | Every call made to it |

**Rules the database enforces itself**

- `audit_events`, `decisions` and `guide_versions` can be added to, never changed or deleted. The one exception is the super user's "Clear the demo" button.
- A decision is refused if the person is not an active underwriter or higher authority, if the value is above their limit, if the file is not with them, or if the same person referred it.
- The person's role, their limit and the insured value are copied into the decision by the database, not by the app.

Built with FastAPI, Pydantic AI, Google Gemini, Postgres and Resend. The font is Public Sans (SIL Open Font License).
