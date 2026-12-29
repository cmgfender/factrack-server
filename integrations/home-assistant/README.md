# Factrack for Home Assistant

Shows your Factrack server in Home Assistant: how many titles have facts, whether it can reach your media server, and,
if you like, what is playing right now with the fact that is on screen.

## Install

1. Copy the `custom_components/factrack` folder into the `custom_components` folder of your Home Assistant
   configuration (create it if it isn't there), then restart Home Assistant.
2. Open **Settings › Devices & services › Add integration** and pick **Factrack**.
3. Type the address you open Factrack at, for example `http://192.168.1.20:8642`.
4. To see what is playing, leave **Also show what is playing** ticked. Home Assistant shows a six-digit code. Open
   Factrack's **Settings › Phones and tablets**, press **Approve** beside that code, then press Submit in Home Assistant.

Following what plays needs Plex, Jellyfin or Emby. With plain media folders you get the counts only.

## What you get

| Entity | What it says |
| --- | --- |
| Titles with facts, Facts, Titles | Your library in numbers |
| Waiting for review, Need subtitles, Failed | Titles that want a look from you |
| Media server | On while Factrack can read Plex, Jellyfin, Emby or your media folders |
| Now playing | The title playing from your library, in any app. Attributes: `state`, `player`, `facts` |
| Fact on screen | The fact showing at this moment, or unknown between facts. The whole text is in the attribute `text`, with `category` and `sources`. Between facts, `next_in_s` says how long until the next one |

A fact also fires the event `factrack_fact` (with `text`, `category`, `title`, `player`, `duration_ms`) at the moment it
comes on screen, for automations.

It follows the playback of the account Factrack is signed in with. To follow someone else in the household, open
Factrack's **Settings › Phones and tablets** and change whose playback **Home Assistant** follows.

## Ideas

Show the fact on a tablet by the sofa, with a Markdown card:

```yaml
type: markdown
content: >
  {% if states('sensor.factrack_fact_on_screen') not in ['unknown', 'unavailable'] %}
  ## {{ state_attr('sensor.factrack_fact_on_screen', 'text') }}
  {% else %}
  {{ states('sensor.factrack_now_playing') }}
  {% endif %}
```

Dim a lamp for as long as a fact is up, or send each fact to a phone:

```yaml
automation:
  - alias: Facts to my phone
    triggers:
      - trigger: event
        event_type: factrack_fact
    actions:
      - action: notify.mobile_app_my_phone
        data:
          title: "{{ trigger.event.data.title }}"
          message: "{{ trigger.event.data.text }}"
```

Factrack can also send its own messages (new facts, problems) to Home Assistant: make an automation with a
**Webhook** trigger, and paste its address into Factrack's **Settings › Advanced › Notifications** as *Another program*.

## Privacy

Everything stays between Home Assistant and your Factrack server. What is playing is asked every 5 seconds while the
integration runs, and only after you approved its code. Remove **Home Assistant** under Phones and tablets to stop it.
