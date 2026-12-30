# What goes to the phone

While no app and no voice client of the person is connected, what Vox has to tell goes to their phone through ntfy (https://ntfy.sh, or a server of one's own). Off until an
address and a topic are set. Personal product only.

| What | When | Words |
|---|---|---|
| Reminder | due | the person's own words, unless they are about health, money or mail, hold a long number or an address, or are long: then only the time |
| Timer, brief, watch, routine, long work, appointment | told to the app and not received by it | a fixed line. No title of an appointment, no result |
| Check-in | made, and no app to show it | its words by the same rule, else a fixed line |
| Approval | waits | "Something waits for your yes in VoxScribe." It is given in the app only |

- **Not connected** means: nobody listened for a minute and a half. The scheduler looks once a minute, so a message comes within about two and a half minutes. A Mac that fell asleep can count as connected
  for some minutes more, until its connection breaks.
- **Once.** It is written down before it is sent: `notification_tries` with channel `phone`, or `phone_sends` for check-ins and approvals. A server that refused is asked three times at most.
- **It still waits in the app.** That the server took a message is no proof that somebody read it.
- On a **quiet day** only reminders and timers go. In the quiet hours the phone makes no sound.
- **The topic is a password.** On a public server whoever knows it reads the messages, and the server's owner can too. Take a long random one. It is never in a log.

Code: `app/local/phone/` (`words.py`, `ntfy.py`, `keeper.py`).
