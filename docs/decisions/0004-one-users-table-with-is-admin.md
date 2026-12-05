# 0004 — One users table with an `is_admin` column

- Status: Accepted
- Date: 2026-12-03
- Constitution: no change (section 5 talks about users and admins as roles, not tables)
- Changes: spec 003 Q10, AC-3.4, AC-7.3, AC-7.4, G14 (which used the `admin_` username prefix)

## Context
- The schema inherited from Transcript_whisper has two account tables, `users` and `admins`, with the same columns (`id`, `username`, `password`).
- Spec 003 needs one `/login` for both roles (Q10). With two tables, `/login` must know which table to check. Spec 003 first solved this with an `admin_` username prefix, enforced by two CHECK constraints (answered 2026-12-01).
- Spec 003 also adds a `refresh_token` table. With two account tables, each token needs two nullable owner columns (`user_id`, `admin_id`) and a CHECK that exactly one is set.
- On 2026-12-03, while writing the prefix migration (T5), the alternative from Q10 was reconsidered: one accounts table with a role column.

## Decision
One `users` table with a column `is_admin Boolean NOT NULL DEFAULT false`. The `admins` table is removed. The `admin_` prefix is dropped.

- The migration copies every admin into `users` with `is_admin = true` (same password hash), then drops `admins`, in one migration. This is safe because there is no production data yet; with production data the change would be split into expand and contract steps ([Fowler, Parallel Change](https://martinfowler.com/bliki/ParallelChange.html)).
- If an admin and a user share a username, the migration fails with an error naming them and changes nothing. Nobody is renamed silently.
- Only the `python -m app.create_admin` script creates admins. `/register` always creates `is_admin = false` users.

Reasons:
- **`/login` does one lookup** by username, with no prefix rule and no guessing of the table.
- **`refresh_token` gets one real foreign key** (`user_id NOT NULL`) instead of two nullable ones plus a CHECK.
- **Admins can have any username.**
- **One place for account data**: the two tables had the same columns, so every change to accounts was made twice.
- Adding more roles later (e.g. read-only) would mean replacing the boolean with a `role` column; that is a small migration from here (Claude's judgment).

## Consequences
- **The separation between roles is no longer structural.** With two tables, a bug in `/register` could only create a user. Now it could create an admin if it ever let the client set `is_admin`: this is mass assignment ([OWASP, Mass Assignment Cheat Sheet](https://cheatsheetseries.owasp.org/cheatsheets/Mass_Assignment_Cheat_Sheet.html)). Mitigation: `/register` has no `is_admin` input, and a test sends `is_admin=true` and checks the stored user is not an admin (spec 003 AC-7.4).
- **Admin checks read `is_admin` from the database**, so removing the flag takes effect on the next request, not when the token expires (spec 003 plan section 2.5). Because of this, access tokens carry no `role` claim (spec 003 Q13, decided 2026-12-03).
- Every query that means "normal users only" must filter `is_admin = false`. Today no endpoint needs this.
- The `admin_` prefix work in progress for T5 (CHECK constraints and their tests) is discarded.
