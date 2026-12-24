"""One-time notice to every active user. Removed after use."""
import time
import bot

MESSAGE = ("🔔 <b>Job Alert Bot updated</b>\n"
           "We've added more company career portals, including Amazon and several Workday ones, and added Ireland and "
           "the Netherlands as locations. To use a new location, type: /location ireland, netherlands\n"
           "This is just a notification.")

users = [{"chat": "test"}] if bot.DRY else bot.api("/api/users")
results = []
for u in users:
    results.append(bot.tg_send(u["chat"], MESSAGE))
    time.sleep(0.2)
print(f"announcement: {sum(r is True for r in results)} sent, {sum(r is not True for r in results)} failed, {len(users)} users")
