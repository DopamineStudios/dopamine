
# Dopamine

The Premium Experience, Minus the paywalls. Dopamine is an infraction-based moderation and utility bot built to be easy to use and customisable while remaining 100% free to use with no paywalls, with easy-to-use in-Discord UI rather than needing to navigate external dashoards. If it exists in the bot, you can use it, no strings attached.

Created by **Dopamine Studios**.

# Invite Dopamine

Invite Dopamine today by [clicking here](https://discord.com/oauth2/authorize?client_id=1411266382380924938).

If you have any questions, suggestions, or issues, you can join the support server by [clicking here](https://discord.gg/b3eUjydwcQ).

# Features

### Moderation & Administration

* Moderation System: A completely customisable, infraction-case-based moderation system where actions (warn, ban, etc.) are abstracted and triggered when a defined warning count is reached, instead of using traditional warn, ban, mute, etc. commands. Includes infraction cases, warning decay feature, and rejoin policy feature. Also supports Message Reporting.

* Comprehensive Logging: Detailed logs for all moderator actions and bot activities.

### Utility & Engagement

* Scheduled Messages: Set up recurring announcements (daily, weekly, monthly) using a simple modal-based setup.

* Starboard & LFG: Community-driven features for highlighting great content or organizing groups for gaming/events.

* Haiku Detection: Automatically detects messages in the 5-7-5 syllable format and reformats them.

* Member Tracker: Tracks server growth with customizable embeds and goal-setting.

* Global Notes: Store and retrieve notes across any server where the bot is present (requires user-install/profile addition).

* Daily Cat Pics: Posts a picture of a cute cat in a channel every day.

# Why Dopamine?

| Feature                            | **Dopamine** | **Typical Corporate Bots** |
|:-----------------------------------|:------------:|:--------------------------:|
| **Completely Free To Use**         |    **✅**    |           **❌**           |
| **Multi-Purpose**                  |    **✅**    |           **✅**           |
| **Zero Paywalls**                  |    **✅**    |           **❌**           |
| **Open Source**                    |    **✅**    |           **❌**           |
| **Infraction-based Moderation**    |    **✅**    |           **❌**           |
| **Easy-To-Use in-Discord UI**      |    **✅**    |           **❌**           |
| **24/7 Uptime**                    |    **✅**    |           **✅**           |
| **Zero Data Selling Policy**       |    **✅**    |           **❌**           |
| **Self-Hostable**                  |    **✅**    |           **❌**           |
| **User-first Philosophy**          |    **✅**    |           **❌**           |
| **Gives you that hit of Dopamine** |    **✅**    |           **❌**           |

## Quick Setup

Follow these steps to set up and run Twilight Discord locally:

1. **Clone the repository:**
   ```bash
   git clone https://github.com/DopamineStudios/dopamine.git
   cd dopamine
   ```

2. **Configure environment variables:**
   Copy [`.env.example`](.env.example:1) to `.env` and configure your credentials:
   ```bash
   cp .env.example .env
   ```
   Open `.env` and set your `DISCORD_TOKEN` (and `TURSO_DATABASE_URL` & `TURSO_AUTH_TOKEN` if you want a cloud database, and adjust any optional settings if needed).

3. **Build and run with Docker Compose:**
   ```bash
   docker compose up --build -d
   ```
   
<small> NOTE: The project and its instructions have been built and tested for Linux. If using a Microslop Winshit operating system, please don't bother us with any issues you may face; they will be ignored and deleted.

# The Team

Dopamine is developed by **Dopamine Studios**. The current team consists of **Smite** and **Pivot**.

---

# License

This project is licensed under the GNU Affero General Public License v3.0 (AGPL-3.0). This means if you modify the bot and run it as a service, you must share your modified source code under the same license.

