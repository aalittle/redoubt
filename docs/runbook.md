# Runbook

How to run Redoubt on your own data. Everything stays on this Mac.

## Start it

Once, and again after pulling new code:

```bash
uv sync
```

```bash
docker compose up -d
```

```bash
uv run redoubt db setup
```

```bash
uv run python web/build.py
```

`db setup` creates the tables or adds new ones. It never removes data, and it is safe to repeat. `build.py` builds the page, and downloads its pinned packages.

Every time:

```bash
uv run redoubt web
```

Open the address it prints, http://127.0.0.1:8321. Ctrl-C stops it. Only this Mac can reach it. The profile switcher says who you are; it is not a login.

After an update (`git pull`), run `uv sync`, `uv run redoubt db setup` and `uv run python web/build.py` again, then restart `redoubt web`. If you skip `db setup`, the Review and Import screens can fail to load, and spending questions are declined.

## Import

1. Download a CSV from your bank.
2. Open **Import** and choose the file.
3. Type the account's name. For a new account, also choose its type.
4. Choose **Import**.
5. The first time, Redoubt shows one row of your file and asks what each part is. Answer, check that the sentences it reads back are true, then choose **Yes, that's right. Import it**. The next file from that account asks nothing.

Importing the same file again is safe: rows already stored are skipped. Read the summary. "Left unpaired" lists possible transfers between your accounts that it was not sure about, so they still count as spending or income.

If a sentence is wrong, change an answer before you import. Nothing is saved until you press the button. If a row can't be read, the page names its line and saves nothing.

The first file decides whether the household is real or fictional. The two can't mix, so use a separate database for the demo.

## Categorize

A new household has no categories. After your first import, the page asks the local model for a list and shows how far it is. Rename, join or drop what you like, then choose **Save**. Saving adds the names only. With no model, it offers a plain list to start from.

You can also do this in a terminal:

```bash
uv run redoubt category suggest
```

It took about 11 seconds for a year of the made-up household on an M5. Then, on **Review**:

1. Read the card. It lists each category with its stores and amounts. **The model guesses, so expect some stores in the wrong place.** Open **Change the suggested categories** to rename one, clear one to drop it, or give two the same name to merge them. Then **Approve**. This adds the categories. Each store's guess then waits under **Categories to set**.
   To write your own list instead, open **Add categories**, type it with commas, choose **Propose**, then **Approve**.
2. Under **Categories to set**, each store is one group, however the bank writes it. Those with a suggestion come first, then those with the most rows. Open a group to see each row's own description, and **untick any that is not that store**. Choose a category and **Save**. When a rule for the next import fits, it is shown under the choice, with every description it matches. **Save** then sets the ticked rows and adds the rule together. Untick the rule to set only the rows. What you unticked stays in the list, unticked: tick it again to give it a category.
3. Approve the rule if it is right. The card shows what it matches today. It may miss some ways the store is written: those come back to this list after an import.
4. Choose **Look for suggestions**. It uses your rules first, then asks the local model about each store that is left. The model has to load, so the start is slow, and it stays in memory until you stop `redoubt web`. **Stop** keeps what it has found. Where no rule fits, a store whose filed purchases all have one category suggests that one. A suggestion changes nothing yet.
5. Open a group to see its rows. **Reject** drops the ticked rows' suggestions, so here tick only the wrong ones. They won't be suggested by that rule again. Then approve all the ticked ones that are left at or above the confidence shown.

With more than 12 categories, every list of them has headings, such as Car or Food & drink. The heading comes from the category's name. If one is in the wrong place, open **Move a category to another section**, choose a section or type a new one, choose **Propose**, then approve it. No total changes.

Some categories are money moving, not spending: a payment to your card, or a move to savings. Open **Leave a category out of totals**, choose the category, choose **Propose**, then approve it. The card shows how much your spending total will change. Do this for card payments: when they are counted, they look like refunds and make spending too low. Transfers with both sides imported, and `Income`, are left out already.

Two groups may be one store under names that share no letters, such as `AMZN MKTP CA` and `AMAZON.CA`. Open **Mark two names as one store**, type both as the groups show them, choose **Propose**, then approve it. The card shows what is at each name. From then on they are one store in every answer and check, and your rules for the store reach both. No transaction changes. To take it back, press **Remove** beside it on the Agent screen.

The local model can look for such names:

```bash
uv run redoubt store suggest
```

Each pair it finds waits in Review as its own card, at most 20 at a time. **It guesses, so read both names before you approve.** Reject a wrong one and it isn't suggested again.

The model doesn't learn, but it is shown how you file. Each time it is asked, it gets some of the stores you have filed and the categories you rejected. So file a few stores in each category first. To see what your examples change, run this in a terminal:

```bash
uv run redoubt categorize --compare
```

It needs 20 stores that you filed yourself, asks about each one twice, and saves nothing. It prints only counts. Each question gets up to 3 minutes, so a slow model can take a while. With `--server-model NAME` it asks another model instead, one that a program such as LM Studio serves on this computer. That program gets the names of your stores, so check that it keeps no log of requests and doesn't pass them to another computer.

A rule's suggestion always has confidence 1, because the rule is yours. A model's guess has no score, and neither has a suggestion from a store's other purchases. So the bulk approval never takes them: approve each one, or choose another category.

After each import, do steps 4 and 5 again.

## The letter

The page opens on **the letter** once someone has a profile. It says how this month stands beside a usual one, what looks odd, what stands out, and what needs you. No model runs. Press a number to see what it is made of, down to the purchases, with how it was asked and the SQL. **What this leaves out** says what the numbers don't count.

Under the letter is **Ask**, and under that is everything enclosed with it: Review, Trends, Regular payments, What you taught me, Your notes, What I may do, the bank file import, and **Ask the model, and see every step**. Press one to open it, and again to close it. At the foot are three promises, each with its proof.

**Since you last looked** says what moved the figures since your last visit, and who did it: files imported, and purchases given a category, moved to another, or left out of totals. Coming back within 30 minutes is the same visit, so a reload keeps the list. What you do while you are there is not in it.

**One thing looks odd** appears only when there is something in it: the same amount charged twice within 3 days at one store, or a steady monthly charge that went up, since the start of last month. It may be nothing. The button that starts with **Expected** proposes to stop flagging that amount at that store. Approve it in Review. To have it flagged again, press **Remove** beside it under What you taught me. A flag never changes a total.

**Leave out** beside a purchase, in the rows behind a number, proposes to leave that one out of every total. Approve it in Review. Each total then says what it is without, such as "Without 1 purchase you left out, $99.00 in all". To count it again, press the number of purchases you left out, in the letter. A pending purchase can't be left out until it has posted.

**Ask** can compare two things ("how much more on dining in October than in September?"), give a percentage ("what percent of my income went to rent?"), and say what was left over. It reads days ("last week", "since October 15") and amounts ("under $20"). Check the lines under the answer: they say how it read the question. When it doesn't know a word, it names the word and gives no answer.

**Split a purchase** is for one that holds things of several categories, such as groceries and a birthday present from the same shop. Under **Teach me something**, on the page What you taught me, choose the purchase, the category that part of it was, and how much. Approve it in Review. The rest stays where it is, so the parts always add up to what the bank says. **Take back a split** puts it all under one category again. In the terminal:

```bash
uv run redoubt split find "general store"                    # shows each purchase with its id
uv run redoubt split add ID Gifts 45.00 Household 12.50      # the rest keeps its category
uv run redoubt split list
uv run redoubt split undo ID
```

Run `uv run redoubt db setup` once after getting this version.

**December, day by day** draws this month's running total beside a usual month, with a band between the lowest and highest past months. The dashed lines show where it could finish: this month so far, plus the least and the most that a past month added after the same day. The sentence says how often a range worked out this way came true. Drag the slider to look back at an earlier day. The line stops at the last day with a purchase, so import your newest files first. It needs 3 full months, and the finish needs 6.

## Trends

**Trips and projects** hold purchases that belong together, whatever their category, so that you can ask "What did the Lisbon trip cost?" Under **Teach me something**, on the page What you taught me:

1. **Name a trip or project**, with its first and last day.
2. **Put a category's purchases in a trip** offers what was bought on those days, one category at a time. Leave rent and bills out by not choosing them. **Put one purchase in a trip** is for one from another day, such as a flight bought earlier.
3. Approve each in Review. The card lists every purchase.

The page **Trips and projects** shows what each came to. Open one to see its purchases, and press **Take out** on one that doesn't belong. A purchase keeps its category, and is in one trip at most. In the terminal:

```bash
uv run redoubt trip add Lisbon 2026-10-03 2026-10-12
uv run redoubt trip find Lisbon                # bought on its days, and in no trip
uv run redoubt trip find Lisbon "air north"    # of any day, by name
uv run redoubt trip put Lisbon ID ID
uv run redoubt trip list                       # also: show NAME, take NAME ID, remove NAME
```

Run `uv run redoubt db setup` once after getting this version.

**Trends** shows the last 12 full months and this one: a bar for each month, and a small line for each category on its own scale. A sentence appears under a line only when the last six months differ from the six before by far more than the usual ups and downs. Most years it says that nothing did. **See the rows** works as in the letter.

**Explain a month** answers why a month was higher or lower. Pick one and press **Explain it**. It lists the categories that made the difference from a usual month, the largest first, with the stores and the largest purchase in each. The lines add up to the whole difference. **See the rows** opens the purchases of one line. It says what differed and not why, and it needs 3 full months. Travel counts here, unlike in the bars above it, and the figure without it is shown too.

**What if** has a slider for each category, starting at its average month. Move one to see what the difference comes to over a year, and in how many past months it was really like that. It is arithmetic and not advice, and nothing is saved.

## Regular payments

**Regular payments** lists what comes back every month or every year, the dearest first, with what it costs in a year. It says what is new, what went up, and what stopped. **See the rows** shows the payments behind each one. No model runs, and it gives no advice.

A new one shows after 3 payments at one price, or 4 if the amount differs each time. Payments that come weekly or every three months are missed. If one shows twice under two names, use **Mark two names as one store** under What you taught me.

To see which ones are for the same thing, ask the local model what each is for:

```bash
uv run redoubt payments suggest
```

Each answer waits in Review. **It guesses, so check each one.** Then the screen shows **More than one for the same thing**, with what those cost over a year. To set one yourself, open **Say what a regular payment is for** under What you taught me. To take one back, press **Remove** beside it there.

A payment counts as stopped only when newer purchases from its account were imported. So import your newest files first.

## What you taught me, and what I may do

**What you taught me** lists the rules you approved, the names you marked as one store, what regular payments are for, the charges you expect, and the categories you left out of totals. **Remove** beside one proposes to take it back. Approve it in Review. A rule then suggests nothing, and what it filed keeps its category. The forms that teach something new are under the list.

**What I may do** shows how its suggestions turned out, by month, with rules and guesses counted apart. A suggestion is right if you approved it and never changed it, so one approved without a close look counts as right too. Below that are what the agent may do, and the last result of `redoubt evals` on this computer.

## Ask

Type a question in plain words, such as "How much did I spend on groceries in October 2026?" **How it was read** shows each part of the question as it was understood, and whether that came from your words or was assumed. Check it before trusting the number. If a part is wrong, pick it under **Something wrong?**, choose **Change**, type the right value, and ask again.

Use your own category names. Singular or plural both work, and so does "and" for "&". If a list has a name it doesn't know, it says so instead of answering for the rest.

The **measure** line names any categories left out of totals. Ask about one by name and you still get its amount.

Rows without a category are in no category total. If a total looks low, check **Categories to set** first.

## See what it did

The trace of the open question is on the right of **Ask the model, and see every step**: every step the harness took, in order. On a narrow window, switch between **Conversation** and **Trace**. Choose a step to see everything it recorded, and the small **i** beside it to see what it is. A part of an answer with a green line under it leads to its step.

Other questions are listed in the order they were asked, including ones an owner asked in the terminal. Choose one to see its trace. The answers themselves are not kept after you leave the page, so ask again to see the number. If you import, approve or change something on the page, older answers say your data may have changed.

## If something goes wrong

| What you see | What to do |
|---|---|
| "Redoubt has stopped on this computer" | Start `uv run redoubt web` again, then press the button. What was on the page is still there |
| "I don't know if that was saved" | Press **Look again** before you repeat anything. The page then shows what was saved |
| "There is no model to ask on this computer" | Totals and questions still work. `scripts/prepare.sh` downloads the model |
| "could not connect to the database" | `docker compose up -d`. If it is running, check the passwords in `.env` and run `uv run redoubt db setup` |
| "the database connection was lost, so this may or may not have been saved" | Look for the change on the page before you do it again |
| "The screens are not built yet" | `uv run python web/build.py` |
| "address already in use" | It is already running, or use `--port 8322` |
| "the CSRF token is missing or wrong" | Reload the page. Another tab changed the profile, or 12 hours passed. |
| "the Host header is not this server" | Use the address it printed, not another name |
| A proposal says it expired | Make it again. Proposals last a day. |

Traces are in `~/.redoubt/traces/`. They hold your questions and the SQL, so treat them as private.

## The same from the terminal

`redoubt import`, `category add`, `category leave-out`, `category count`, `rule add`, `categorize`, `suggestions`, `correct`, `proposals`, `approve`, `reject`, `ask`, `trace`. Each explains itself with `--help`.
