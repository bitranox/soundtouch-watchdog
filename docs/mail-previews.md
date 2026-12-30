# What the mails look like

These are the sample mails that `soundtouch-watchdog mail-preview` writes, as pictures. The speakers and
faults in them are made up. To see all of them on your own computer, in English or one of the other
languages, run:

```bash
soundtouch-watchdog mail-preview --out ./preview --language en
```

Not every mail reaches you: by default most are sent only when something is wrong. You choose that for each
kind of message, see
[Messages: which notifier is sent what](../CONFIG.md#messages-which-notifier-is-sent-what).

- [Alerts](#alerts)
- [The daily Wi-Fi report](#the-daily-wi-fi-report)
- [Repairs](#repairs)
- [The watchdog about itself](#the-watchdog-about-itself)
- [On a phone and in dark mode](#on-a-phone-and-in-dark-mode)

## Alerts

Something is wrong. Each card names the speaker, the fault, since when, and what to do about it.

<img src="images/mail/alerts.png" width="680" alt="Mail with two alerts: buttons 2 and 5 missing on the Kitchen speaker, and a living room speaker that did not answer">

Speakers that stop answering can be reported together, as one alert for the site:

<img src="images/mail/site-unreachable.png" width="680" alt="Mail with one alert for the site: Bedroom, Hall and Office did not answer">

It is fine again:

<img src="images/mail/recoveries.png" width="680" alt="Mail with two recoveries: the AfterTouch service and the Bedroom speaker are fine again">

## The daily Wi-Fi report

Once a day, when [Wi-Fi sampling](../CONFIG.md#wi-fi-sampling) is on: an overview, then one card per speaker with
yesterday's signal, the last seven days hour by hour, the channels, and what happened. This is the upper part.
[The whole report](images/mail/wifi-report.png) shows four speakers.

<a href="images/mail/wifi-report.png"><img src="images/mail/wifi-report-top.png" width="680" alt="Upper part of the Wi-Fi report: an overview of four speakers, the legend of the colours, and the card of the Kitchen speaker with its signal charts and one dropout"></a>

When the report cannot be made, you get the reason instead:

<img src="images/mail/wifi-report-not-made.png" width="680" alt="Mail saying that the Wi-Fi report could not be made, with the reason">

## Repairs

What a [repair](alerts.md#the-repairs) did, or why it could not. Here two clocks, one of them set and one not:

<img src="images/mail/repairs.png" width="680" alt="Mail with two clock repairs: Kitchen held, Old adapter could not be reached over ssh, with the command that fixes it">

A dry run only says what it would have done:

<img src="images/mail/dry-run-repair.png" width="680" alt="Mail with a dry-run clock repair for the Bathroom speaker">

A preset put back:

<img src="images/mail/preset-repair.png" width="680" alt="Mail with a preset repair: button 1 written, every speaker of the account holds it">

Two stuck speakers, woken by a press of their power button:

<img src="images/mail/power-presses.png" width="680" alt="Mail with two power presses, for the Bathroom and the Hall speaker, and what each speaker did afterwards">

## The watchdog about itself

The first look at your site, which later passes compare with:

<img src="images/mail/first-pass-summary.png" width="680" alt="Mail listing the watched speakers, their account and their number of presets">

It was not running for a while and has started again:

<img src="images/mail/start.png" width="680" alt="Mail saying from when to when the watchdog was not running">

Its own passes fail:

<img src="images/mail/failing-passes.png" width="680" alt="Mail saying that three passes failed in a row because the disk is full">

Messages that the hourly limit held back:

<img src="images/mail/held-back.png" width="680" alt="Mail listing two messages held back by the limit of one message every 60 minutes">

The test message of `soundtouch-watchdog test-alert`:

<img src="images/mail/test-alert.png" width="680" alt="Test message">

## On a phone and in dark mode

The same alerts and the start of the same Wi-Fi report on a phone
([the whole report on a phone](images/mail/wifi-report-phone.png)):

<img src="images/mail/alerts-phone.png" width="330" alt="The two alerts at the width of a phone"> <img src="images/mail/wifi-report-phone-top.png" width="330" alt="The start of the Wi-Fi report at the width of a phone">

In a mail program that is set to dark:

<img src="images/mail/alerts-dark.png" width="680" alt="The two alerts on a dark background">
