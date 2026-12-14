---
schedule: "0 9 * * *"
tools: [task_proposals]
channel: telegram
budget_usd: 0
skip_if_empty: true
# off (owner 2026-11-09): new tasks are decided in Recall's «Нові» block, not in Telegram
enabled: false
---
Щоденна пачка пропозицій задач (до 10): що · для кого · строк · важливість · джерело, під кожною «Так / Ні».

Повідомлення складає код без моделі (budget_usd: 0): цей текст лише описує трубу.
