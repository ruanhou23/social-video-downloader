# Tải Video Mạng Xã Hội

Repo: https://github.com/ruanhou23/social-video-downloader

Dán link, tải video từ YouTube, TikTok, Facebook, Instagram, X/Twitter, Threads,
Reddit, Vimeo, Dailymotion, Twitch, Bilibili và 1000+ trang khác (động cơ yt-dlp).

> Chỉ tải nội dung của chính bạn, nội dung được cấp phép hoặc nền tảng cho phép tải.
> Tôn trọng bản quyền và điều khoản của từng nền tảng.

## Cài đặt

Cần Python 3.10+ và ffmpeg. yt-dlp sẽ tự cài/cập nhật qua pip khi chạy lần đầu.

- Windows: cài Python từ python.org (tick "Add to PATH"), cài ffmpeg
  (`winget install Gyan.FFmpeg`), rồi bấm đúp `chay-windows.bat`.
- Linux: `sudo apt install python3 python3-pip ffmpeg`, rồi chạy `./chay-linux.sh`.

## Dùng giao diện web (dễ nhất)

Bấm đúp file chạy, trình duyệt mở `http://127.0.0.1:8765` với giao diện
**Ken Downloader** nền tối hiện đại: dán link (tự nhận diện nền tảng), chọn
chất lượng và định dạng bằng thẻ bấm, tuỳ chọn cả playlist, phụ đề, cookie
trình duyệt. Bấm **Tải ngay**.

- **Chọn nơi lưu**: bấm 📁 Chọn thư mục (hộp chọn của hệ điều hành) hoặc dán đường dẫn;
  app nhớ thư mục lần trước. Nút **Mở thư mục** mở nơi lưu trong Explorer/Finder.
- **Thanh tiến trình thật**: phần trăm, tốc độ tải, thời gian còn lại, hàng đợi nhiều link.
- **Tab Kết quả đã tải**: danh sách video đã tải kèm ảnh bìa, dung lượng, ngày tải;
  bấm ▶ Xem để phát ngay trong trình duyệt, **Tải lại** theo link gốc, hoặc **Xoá**.

## Dùng dòng lệnh

```bash
python downloader.py "https://www.youtube.com/watch?v=..."          # chất lượng tốt nhất
python downloader.py -q 720 -o videos "link1" "link2"                # 720p, thư mục videos
python downloader.py --format mp3 "link"                             # chỉ tiếng MP3
python downloader.py --batch links.txt                               # nhiều link, mỗi dòng 1 link
python downloader.py --playlist --subs "link playlist"               # cả playlist + phụ đề
python downloader.py --cookies-browser chrome "link"                 # nội dung bạn đã đăng nhập
python downloader.py --info "link"                                   # chỉ xem thông tin
python downloader.py --update                                        # cập nhật yt-dlp
python downloader.py --web                                           # giao diện web
```

## Lưu ý

- Video riêng tư/yêu cầu đăng nhập: dùng `--cookies-browser chrome` (đóng Chrome trước nếu lỗi).
- Nền tảng đổi cách phát video thì chạy `--update` để cập nhật yt-dlp.
- Không có ffmpeg thì video ghép hình+tiếng và MP3 có thể lỗi.
