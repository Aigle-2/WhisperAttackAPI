@echo off
setlocal
set "env_name="
echo.
echo Select the provider API key to store in your Windows user environment.
echo The key is not written to settings.cfg and is not stored in this folder.
echo.
echo Speech-to-text:
echo  1. ElevenLabs  - ELEVENLABS_API_KEY
echo  2. OpenAI      - OPENAI_API_KEY  (also for the AI fallback)
echo  3. Deepgram    - DEEPGRAM_API_KEY
echo.
echo AI fallback (optional, off by default):
echo  4. Anthropic   - ANTHROPIC_API_KEY
echo  5. Gemini      - GEMINI_API_KEY
echo  6. Mistral     - MISTRAL_API_KEY
echo  7. Groq        - GROQ_API_KEY
echo  8. OpenRouter  - OPENROUTER_API_KEY
echo  9. DeepSeek    - DEEPSEEK_API_KEY
echo 10. xAI         - XAI_API_KEY
echo 11. Together    - TOGETHER_API_KEY
echo 12. Cortecs     - CORTECS_API_KEY
echo 13. Custom      - LLM_API_KEY  (set llm_api_key_env=LLM_API_KEY)
echo.
set /p provider="Provider number: "

if "%provider%"=="1" set "env_name=ELEVENLABS_API_KEY"
if "%provider%"=="2" set "env_name=OPENAI_API_KEY"
if "%provider%"=="3" set "env_name=DEEPGRAM_API_KEY"
if "%provider%"=="4" set "env_name=ANTHROPIC_API_KEY"
if "%provider%"=="5" set "env_name=GEMINI_API_KEY"
if "%provider%"=="6" set "env_name=MISTRAL_API_KEY"
if "%provider%"=="7" set "env_name=GROQ_API_KEY"
if "%provider%"=="8" set "env_name=OPENROUTER_API_KEY"
if "%provider%"=="9" set "env_name=DEEPSEEK_API_KEY"
if "%provider%"=="10" set "env_name=XAI_API_KEY"
if "%provider%"=="11" set "env_name=TOGETHER_API_KEY"
if "%provider%"=="12" set "env_name=CORTECS_API_KEY"
if "%provider%"=="13" set "env_name=LLM_API_KEY"

if "%env_name%"=="" (
  echo Invalid provider selection.
  echo.
  pause
  exit /b 1
)

powershell -NoProfile -ExecutionPolicy Bypass -Command "$envName = '%env_name%'; $key = Read-Host ('Paste API key for ' + $envName) -AsSecureString; $bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($key); try { $plain = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($bstr); if ([string]::IsNullOrWhiteSpace($plain)) { throw 'No API key entered.' }; [Environment]::SetEnvironmentVariable($envName, $plain, 'User'); Write-Host ''; Write-Host ('Done. Stored ' + $envName + '. Close and reopen VAIVOX if it was already running.') } finally { if ($bstr -ne [IntPtr]::Zero) { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr) } }"
echo.
pause
