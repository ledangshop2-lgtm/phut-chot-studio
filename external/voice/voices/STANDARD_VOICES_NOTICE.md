# Nguồn nhóm giọng quốc tế chuẩn

136 file `std_*.wav` quốc tế được tổng hợp bằng các giọng neural theo locale
của Microsoft thông qua dự án `edge-tts` 7.2.8. Hai file Việt Nam
`std_vi_vn_f.wav` và `std_vi_vn_m.wav` được tạo từ mẫu miền Bắc Ngọc/Tuyên của
VieNeu-TTS, giấy phép CC BY-NC 4.0, chỉ dùng phi thương mại và phải ghi nguồn
`pnnbao-ump`. Mỗi file được dùng làm tham chiếu để tạo hồ sơ OmniVoice cục bộ.

- Danh sách locale và câu bản địa: `standard_voice_catalog.py`
- Công cụ tạo: `make_standard_voices.py`
- edge-tts: https://github.com/rany2/edge-tts
- Danh mục ngôn ngữ/giọng Microsoft: https://learn.microsoft.com/azure/ai-services/speech-service/language-support

Các mẫu đã được đổi về mono 24 kHz, cân khoảng -22 dBFS và giới hạn peak ở
-7 dBFS. Các giọng quốc tế được tạo chậm hơn 10%; nữ hạ pitch 6 Hz và nam hạ
3 Hz để có chất trung tuổi, nhẹ nhàng hơn. Việc sử dụng hay phân phối đầu ra
của dịch vụ Microsoft có thể chịu điều khoản riêng; cần kiểm tra điều khoản
hiện hành trước khi phân phối hoặc dùng thương mại.
