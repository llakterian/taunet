# Security policy

The public site at https://taunet.pages.dev is static. It serves four files,
HTML, CSS, JavaScript and a data snapshot. There is no server side code, no
database, no login and no user input on that site.

## What we do to keep it safe

- A strict content security policy allows only files from our own origin.
- No third party scripts, fonts, trackers or external resources.
- Framing is denied and cross origin access is restricted.
- The data snapshot contains public program names, rewards, dates, scopes and
  links. It contains no tokens, API keys, emails or private data.
- All text from external feeds is escaped before it reaches the page.

## Reporting a problem

Email lakterian9@gmail.com with what you saw, the page URL and the time. If the
issue is in a linked program page, report it to that platform instead. We do
not run a bounty on this tool itself, but we will acknowledge a real issue and
fix it quickly.

Please do not test the site with destructive traffic. It is a read only page.
