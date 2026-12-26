# 아키 GPT-SoVITS 레퍼런스 음성 및 v3 가중치 안내 (v0.4.2)

## 확정 레퍼런스 음성 (`assets/18_ref_cut.wav` 실제 포함됨)
- **파일 경로**: `assets/18_ref_cut.wav` (기본 `voice.gpt_sovits.ref_audio_path`)
- **출처**: Google Drive `aki-voice-dataset/18_ref_cut.wav`
- **크기 / 포맷**: `458,478 bytes` · 모노(1ch) · `24,000 Hz` · `16-bit PCM` · **`9.550초`**
- **SHA-256**: `cf488918e5b035bc3c13ebdcd0612b8cff2f2f2b8f93d5684237d5a87fecdb13`
- **확정 `prompt_text` (두 문장)**:
  ```text
  창문을 열어 보니까 바람이 차갑고 공기가 아주 맑더라고요. 오전에는 밀린 일을 정리하고, 점심에는 따뜻한 국밥을 먹었어요.
  ```
- **확정 파라미터**: `text_split_method: "cut1"`, `extra_params: {"temperature": 1}`, `text_lang: "ko"`, `prompt_lang: "ko"`

> 참고: 기존 `assets/aki_ref_10s.wav`(구 보컬 `aki-s03-t1.wav`, 11.80초)는 참고 비교용으로 폴더에 남겨 두었으며, 기본값은 확정 **`assets/18_ref_cut.wav`**입니다.

## 완료된 코랩 v3 가중치 (Google Drive `aki-voice-dataset/v3-weights`)
- **SoVITS 최종**: `aki_v3_e12_s1500.pth` (165MB)
- **GPT 최종**: `aki_v3-e30.ckpt` (148MB)
- 트레이 **설정 → SoVITS (.pth) / GPT (.ckpt) [찾아보기]**로 선택 후 **[저장 및 적용]**을 누르면 재시작 없이 즉시 반영됩니다.
