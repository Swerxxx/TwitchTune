TwitchTune Desktop Widget assets / Edge style
Three palettes: green (approved dirty chrome), cobalt, ice. PNG art has no track/requester/queue/rating text. Actual runtime has no Node/Python/Canvas dependency: just read PNG with Qt and paint controls dynamically. All PNGs at 2x, logical geometry.json coordinates use original 1x layout. Store the folders together; maintain aspect ratio.
Now: base at 0,0; disc at 40,38 (160×160) rotate in place around 120,118; fixed hub at 80,78. Draw live requester, title, time, progress; optional artist.
Queue: 780×236 (padded from original 748×224). Draw three live upcoming tracks with rank/title/requester/time. Header, names and times not baked.
Rating: 350×510, five labels/value/sliders and one Save. The actual controls, validation and score calculations must come from TwitchTune. Existing current-track rating semantics are authoritative; do not copy this sample's score or localStorage from mockup.
Preview PNG is illustration with fictional content only. Node source (drawing-only) and Python palette/export script are optional design-time regeneration. No music, protected recordings, network requests or application repo modifications.
