# ADM Phone Settings

- R-settings-1: Numbers are saved in E.164 form, and text that is not a phone number is refused.
- R-settings-2: A number cannot forward to itself.
- R-settings-3: A Twilio number has one forwarding rule, however it is typed.
- R-settings-4: SAS rings for at least 5 seconds, the shortest time Twilio accepts.
- R-settings-5: The Messaging Service SID is MG and 32 hexadecimal digits. Spaces around it are removed and anything else is refused.
