# Forwarded calls

- R-voice-1: A call to a business number rings that business's SAS number for the set time and is logged as an incoming call.
- R-voice-2: A caller who hides their number also rings SAS and is logged, under the number for withheld callers.
- R-voice-3: A call that Twilio sends again rings SAS again and is logged once.
- R-voice-4: Calls are recorded only when the CRM's Twilio settings say so.
- R-voice-5: A call to a number without a forwarding rule is refused.
- R-voice-6: When the call to SAS ends, the log gets its outcome, length and end time. The end of a call that was never logged is refused.
