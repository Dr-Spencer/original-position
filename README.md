# Original Position

A group simulation of John Rawls' original position. One shared screen (in the room or on Zoom), and each player joins on their own device.

## Same room, same Wi-Fi

1. Double-click `Start game.bat`. It opens the shared screen in your browser.
2. The first time, Windows may ask about network access. Allow it on private networks, or phones cannot connect.
3. Players scan the QR code or type the address and code.

Some school and office networks stop devices from talking to each other. If phones cannot connect, host it online instead.

## Online, for Zoom

The game needs a running server, so GitHub Pages cannot host it. Any host that runs Python can. For example, on Render:

1. Put the contents of this folder in a GitHub repository.
2. On render.com choose New, then Web Service, and select the repository (a public one can be pasted in by its address). Language: Python. Build command: `true`. Start command: `python server.py`. Plan: Free. (Or choose New, then Blueprint, which reads these settings from `render.yaml`.)
3. Open `https://your-address/host` and share that window on Zoom. Players go to `https://your-address`.

Run only one copy (instance) of the server. Games live in memory, so a restart or redeploy ends games in progress. Render's free plan sleeps after 15 minutes without visitors and takes about a minute to wake, so open the page a couple of minutes before you start. Render also says it may restart a free service at any time, so consider a paid plan for an event that matters.

## Changing the content

Rules, social positions and how each rule affects each position are all in `content.py`. You can also add your own rules in the lobby without editing anything. Those have no scored effects, but their comments and votes still appear at the reveal.

## Trying it alone

Start a game, then run `python test_game.py --join CODE 5` to add five robot players. `python test_game.py` runs the automated checks.
