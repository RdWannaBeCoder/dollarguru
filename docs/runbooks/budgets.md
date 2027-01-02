# Budgets

How budgets count (M1.9), and what to check when a number looks wrong. The rules in full are in
`docs/specs/M1.9.md` §3.

## 1. After deploying this version

Migration `0015_budgets` runs with the deploy. Nothing else is needed: no job, no backfill. Open
**Budgets** in the console, look at "Your usual month", and create one. Nothing is stored about a
period, so every page shows the ledger as it is now.

On the iPhone, budgets are in **Money > Budgets**. Deploy the server before you install that version
of the app.

## 2. What counts

- Purchases, bills and fees, each split on its own line. Refunds lower spending in the month they
  arrive.
- Not transfers, card payments, income, or anything marked "leave out".
- Savings, mortgage and loan payments only when the budget has a line for that category.
- Business and rental rows only when the budget says so.
- Pending rows are shown apart and are in the projection, not in "spent".
- Unsorted purchases are in the total and in Everything else. Unsorted deposits are nowhere.

One transaction can count in several budgets. That never changes your spending.

## 3. A number looks wrong

| You see | Look at |
|---|---|
| A purchase is missing | Its page, **Counts in**. It says which budgets have it and whether someone chose that by hand |
| A line reads low | "not sorted" on the budget: sort those in **Review** |
| A refund is in the wrong month | On its page, give a date in the right period and press **Count in that period** |
| "had no exchange rate" | The Bank of Canada rates job on **Ops > Jobs**. The rows count as soon as the rate is there |
| No projection | There is no full earlier period yet, or the budget is an event |
| "Early estimate" | The projection rests on one or two earlier periods |
| "the plan changed" on saving | Someone saved first. Reload and make the change again |

## 4. Changing and ending a budget

A change applies to this period, from this period on, or from the next one; older periods keep
their plan. How often a budget repeats can't change: archive it and make a new one. Archiving
deletes nothing and can be undone on the budget's page.

Owners and adults can change budgets. Everyone in the household can see them.
