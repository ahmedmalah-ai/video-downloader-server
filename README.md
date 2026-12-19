---
title: Video Downloader
emoji: 🎬
colorFrom: green
colorTo: blue
sdk: docker
app_port: 7860
pinned: false
---

# سيرفر تحميل الفيديو

سيرفر خفيف: يستقبل لينك فيديو ويرجع ملف MP4 بأعلى جودة مع الصوت (دمج yt-dlp + ffmpeg).

- `GET /health` — فحص إن السيرفر شغال.
- `POST /download` بجسم `{"url": "https://..."}` — يرجع ملف `video.mp4`.

للاستخدام مع الفيديوهات اللي يملكها صاحب السيرفر أو عنده إذن بتحميلها.
