# GPT-SoVITS 한국어 패치 안내 (`korean.py` · `start_api_v2.bat`)

Windows 11 Pro에서 GPT-SoVITS v5 `api_v2.py`를 한국어(`ko`)로 안정적으로 실행하고, `aki-agent v0.4`가 콘솔 창 없이 서버를 자동 관리할 수 있도록 하는 패치 안내입니다.

> **주의**: GPT-SoVITS 원본 파일은 수정하기 전에 반드시 백업(`.bak`)하세요.

## 1. `korean.py` 패치 (한국어 G2P·인코딩·문장 분할 안정화)

1. GPT-SoVITS 설치 폴더에서 아래 파일을 찾습니다.
   ```text
   <GPT-SoVITS 폴더>\GPT_SoVITS\text\korean.py
   ```
2. 원본을 `korean.py.bak`으로 복사해 백업합니다.
3. Windows 콘솔/파이썬 기본 인코딩(cp949) 환경에서 한글 자모 분리·사전 로딩 오류가 나지 않도록 아래 항목을 점검·적용합니다.
   - **파일 읽기 UTF-8 고정**: `open(...)` 호출부에 `encoding="utf-8"`이 빠져 있다면 추가합니다.
   - **`g2pk2` / `jamo` / `ko_pron` import 및 숫자·영문 정규화**:
     - `aki-agent` 쪽 `runtime\python.exe`에서 아래 명령으로 한국어 의존성이 정상 import 되는지 확인합니다.
       ```bat
       cd /d "<GPT-SoVITS 폴더>"
       runtime\python.exe -c "import g2pk2, jamo; print('OK')"
       ```
     - 오류가 나면 `runtime\python.exe -m pip install g2pk2 jamo`로 보강합니다.
   - **긴 문장 쉼표 토막 방지 (`cut1` 권장)**:
     - v0.3의 `text_split_method: "cut5"`는 쉼표(`,`)마다 문장을 잘라 0.3~0.5초의 부자연스러운 빈틈이 생깁니다.
     - `aki-agent v0.4` 기본값은 이미 **`text_split_method: "cut1"`**, **`extra_params: {"temperature": 1}`**로 변경되어 있습니다.
4. 패치 후 아래 단건 점검으로 한국어 텍스트가 깨지지 않고 분절되는지 확인합니다.
   ```bat
   cd /d "<GPT-SoVITS 폴더>"
   set PYTHONUTF8=1
   runtime\python.exe -c "from GPT_SoVITS.text.korean import text_normalize; print(text_normalize('안녕하세요, 오늘도 좋은 하루예요!'))"
   ```

## 2. `start_api_v2.bat` 권장 작성 예시 (수동 실행/디버깅용)

`aki-agent v0.4`는 트레이 시작 시 자동으로 `api_v2.py`를 `CREATE_NO_WINDOW`로 띄웁니다. 다만 수동으로 서버를 띄워 테스트하거나 로그를 눈으로 볼 때는 `<GPT-SoVITS 폴더>\start_api_v2.bat`을 아래처럼 만들어 두면 편리합니다.

```bat
@echo off
setlocal EnableExtensions
cd /d "%~dp0"

chcp 65001 >nul
set "PYTHONUTF8=1"
set "PYTHONIOENCODING=utf-8"

if not exist "runtime\python.exe" (
    echo [ERROR] runtime\python.exe not found in %CD%
    pause
    exit /b 1
)

echo Starting GPT-SoVITS API server on http://127.0.0.1:9880 ...
"runtime\python.exe" api_v2.py -a 127.0.0.1 -p 9880 -c GPT_SoVITS/configs/tts_infer.yaml
pause
```

> **참고**: `start_api_v2.bat`으로 서버를 먼저 켜 둔 상태에서 `aki-agent v0.4`를 실행하면, `aki-agent`는 `http://127.0.0.1:9880` 헬스체크를 통과해 **기존 서버를 그대로 재사용(`owned=False`)**하며 종료할 때도 그 서버를 끄지 않습니다.

## 3. 자주 발생하는 증상과 확인 포인트

- **목소리가 `edge_tts`로 자동 폴백됨**:
  - `outputs/logs/gpt_sovits_server.log` 파일 끝부분을 열어 `api_v2.py` 오류나 `ModuleNotFoundError`가 있는지 확인하세요.
- **첫 문장은 나오는데 이후 문장 사이가 너무 끊김**:
  - `config/agent.json`의 `voice.gpt_sovits.text_split_method`가 `"cut1"`인지 확인하세요(`cut5` 아님).
- **억양/발음이 부자연스러움**:
  - `ref_audio_path`가 9.55초 확정 레퍼런스(`assets/aki_ref_10s.wav`)인지, `prompt_text`가 확정된 두 문장과 정확히 일치하는지 확인하세요.
  - `extra_params.temperature`가 `1`인지 확인하세요.
