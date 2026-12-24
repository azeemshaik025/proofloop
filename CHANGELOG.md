# Changelog

What changes for people who use Teruji, newest first. The form is [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).

## [Unreleased]

Makes your code keep its promises. Tests what your app promises, fixes and revalidates the broken pieces, and keeps the promise.

The first release:

- `teruji try` finds a planted bug in a sample app. It needs Docker, and no API key.
- `teruji profile guide` tells your coding agent how to write a profile: what your docs promise, with a test for each promise.
- `teruji run` tests the promises in your profile on your app, in Docker. It only finds bugs.
- `teruji run --fix` also lets [the model](https://teruji.dev/docs/limits#where-your-code-goes) write fixes. That needs your own API key, costs money and sends your code to the company that runs the model. Plain code decides which fix is kept. The fixes are commits on a separate branch.
- Each run writes a report, and a page that you can follow in a browser.
- `teruji pull-request` opens a pull request with the fixes of a run, with your own GitHub login. It shows you the text first, and asks.

It works with API backends for now. [What works today](https://teruji.dev/docs/limits#what-works-today)
