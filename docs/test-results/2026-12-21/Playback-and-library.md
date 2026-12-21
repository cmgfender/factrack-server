# Library startup and playback timing

- With the first library scan held open, the browser used to wait for it before receiving the page. The page now loads independently and round trips only the list fields. The ordinary item response remains available to existing clients.
- Three isolated names in unrelated scenes hid nine of twelve test notes and shifted the others by 97 to 272 seconds. All twelve now follow the verified subtitle times. A separate test keeps three consistent short lines on a genuinely shorter cut.
- A frozen playback position could leave already scheduled facts active until the next five-minute refresh. The first stale report now clears upcoming notes, and a new position restarts them. Paused sessions do not trigger that transition.
- With four deliveries held open, a fifth could still send a playing update after a stop. It now checks for newer playback information before sending.
- At double speed the browser displayed a minute until a fact thirty seconds away. It now shows the actual wait while playing and the movie timestamp while paused. A temporary failure loading notes retries without waiting for the regular refresh.
