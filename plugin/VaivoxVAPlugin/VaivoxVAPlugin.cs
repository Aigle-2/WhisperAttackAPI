using System;
using System.Globalization;
using System.IO;
using System.Net;
using System.Net.Sockets;
using System.Reflection;
using System.Text;
using System.Threading;
using System.Threading.Tasks;

namespace VaivoxServerCommand
{
    /// <summary>
    /// Result of deciding whether VoiceAttack has (and dispatched) a command for a
    /// piece of text. Pure data — no VoiceAttack dependency — so it is unit-testable.
    /// </summary>
    public struct MatchResult
    {
        public bool Matched;
        public string ResolvedCommand;

        public MatchResult(bool matched, string resolvedCommand)
        {
            Matched = matched;
            ResolvedCommand = resolvedCommand;
        }
    }

    /// <summary>
    /// Seam over VoiceAttack's command surface (<c>vaProxy.Command.Exists/Execute</c>).
    /// Lets <see cref="VA_Plugin.Decide"/> be tested with an in-memory fake — no
    /// <c>vaProxy</c>, no VoiceAttack install.
    /// </summary>
    public interface ICommandProbe
    {
        bool Exists(string text);
        void Execute(string text);
    }

    /// <summary>
    /// State of <see cref="CommandLineAccumulator"/> after feeding a chunk.
    /// </summary>
    public enum AccumulationState
    {
        /// <summary>No terminator yet and under the cap — the caller may keep reading.</summary>
        NeedMore,

        /// <summary>A newline arrived and the framed line fits the cap — the message is complete.</summary>
        Complete,

        /// <summary>The hard byte cap was exceeded — close the connection without executing.</summary>
        Overflowed,
    }

    /// <summary>
    /// Pure, socket-free assembly of one inbound command from TCP chunks — unit-tested in
    /// plugin/VaivoxVAPlugin.Tests, no network involved. Raw bytes are accumulated and only
    /// decoded to UTF-8 once, at the end, so a multi-byte character split across a chunk
    /// boundary is reassembled intact. Framing rules:
    /// <list type="bullet">
    /// <item>a newline terminates the message (bytes after the first LF are ignored);</item>
    /// <item>the VAIVOX sink's actual framing sends NO newline — the network loop decides
    /// completion (EOF, or no more buffered bytes) and then calls <see cref="GetText"/>;</item>
    /// <item>a message exceeding the byte cap is an overflow — the caller must close the
    /// connection without executing anything.</item>
    /// </list>
    /// </summary>
    public sealed class CommandLineAccumulator
    {
        /// <summary>
        /// Hard cap on one inbound command, in bytes. Far above any real command text, but
        /// small enough that a flooding client is cut off almost immediately.
        /// </summary>
        public const int DefaultMaxBytes = 8 * 1024;

        private readonly MemoryStream _buffer = new MemoryStream();
        private readonly int _maxBytes;

        public CommandLineAccumulator()
            : this(DefaultMaxBytes)
        {
        }

        public CommandLineAccumulator(int maxBytes)
        {
            if (maxBytes <= 0)
            {
                throw new ArgumentOutOfRangeException(nameof(maxBytes));
            }

            _maxBytes = maxBytes;
        }

        /// <summary>
        /// Append <paramref name="count"/> bytes of <paramref name="chunk"/> and report
        /// whether the message is complete, still growing, or over the cap. A line that
        /// terminates within the cap wins over the raw-size check, so a newline arriving in
        /// the very chunk that crosses the cap still completes when the framed content fits.
        /// </summary>
        public AccumulationState Feed(byte[] chunk, int count)
        {
            if (chunk == null)
            {
                throw new ArgumentNullException(nameof(chunk));
            }

            if (count < 0 || count > chunk.Length)
            {
                throw new ArgumentOutOfRangeException(nameof(count));
            }

            _buffer.Write(chunk, 0, count);

            int newlineIndex = IndexOfNewline();
            if (newlineIndex >= 0)
            {
                // newlineIndex == framed content length (bytes before the LF).
                return newlineIndex <= _maxBytes
                    ? AccumulationState.Complete
                    : AccumulationState.Overflowed;
            }

            return _buffer.Length > _maxBytes
                ? AccumulationState.Overflowed
                : AccumulationState.NeedMore;
        }

        /// <summary>
        /// Decode the accumulated message: UTF-8 up to (and excluding) the first LF,
        /// tolerating an optional preceding CR; the whole buffer verbatim when no newline
        /// was received (the sink's actual framing). Decoding happens once, over the full
        /// byte run, so multi-byte characters split across chunks come out intact.
        /// </summary>
        public string GetText()
        {
            byte[] bytes = _buffer.ToArray();
            int end = Array.IndexOf(bytes, (byte)'\n');
            if (end < 0)
            {
                end = bytes.Length;
            }

            if (end > 0 && bytes[end - 1] == (byte)'\r')
            {
                end--;
            }

            return Encoding.UTF8.GetString(bytes, 0, end);
        }

        private int IndexOfNewline()
        {
            byte[] raw = _buffer.GetBuffer();
            int length = (int)_buffer.Length;
            for (int i = 0; i < length; i++)
            {
                if (raw[i] == (byte)'\n')
                {
                    return i;
                }
            }

            return -1;
        }
    }

    public class VA_Plugin
    {
        // Ports mirror VAIVOX's ProductIdentity (ADR-0002): the app's inbound control
        // socket is 65432; this plugin's listener (for results) is 65433.
        private const string Server = "127.0.0.1";
        private const int ControlPort = 65432;
        private const int ListenerPort = 65433;
        private const string StartVaivoxRecordingContext = "Start VAIVOX Recording";
        private const string StopVaivoxRecordingContext = "Stop VAIVOX Recording";

        private static bool _isRunning = true;
        private static TcpListener _listener = null;

        public static string VA_DisplayName()
        {
            return "VAIVOX";
        }

        public static string VA_DisplayInfo()
        {
            return "VAIVOX Server Command plugin";
        }

        public static Guid VA_Id()
        {
            // Fresh GUID for VAIVOX — distinct from the upstream WhisperAttack plugin
            // so VoiceAttack treats it as a separate plugin (ADR-0002). The bundled
            // "VAIVOX - VA Profile.vap" binds the plugin by THIS GUID; do not change it.
            return new Guid("{ED0BA443-726F-4A9F-AF05-DB400F39A501}");
        }

        public static void VA_StopCommand()
        {
        }

        /// <summary>
        /// The plugin assembly version (from <c>VaivoxVAPlugin.csproj</c>'s
        /// <c>AssemblyVersion</c>), e.g. <c>"1.0.0.0"</c>. Logged at the
        /// <see cref="VA_Init1"/> handshake next to <see cref="MatchProtocolVersion"/> so a
        /// plugin/app version mismatch is visible in the VoiceAttack log (M6 version stamp).
        /// </summary>
        public static string AssemblyVersion()
        {
            Version version = Assembly.GetExecutingAssembly().GetName().Version;
            return version != null ? version.ToString() : "unknown";
        }

        public static void VA_Init1(dynamic vaProxy)
        {
            // Re-arm the accept loop: VA_Exit1 clears this flag, and if VoiceAttack ever
            // re-initializes the plugin in-process the listener would otherwise bind but
            // never accept — connects land in the backlog and no command executes,
            // silently.
            _isRunning = true;

            // Version stamp (M6): log the plugin assembly + return-channel protocol version
            // at startup so a plugin/app mismatch is visible. The protocol version mirrors
            // Python's MATCH_PROTOCOL_VERSION (protocol.py) — the two are independently
            // pinned and asserted equal by the shared golden vectors.
            vaProxy.WriteToLog(
                string.Format(
                    CultureInfo.InvariantCulture,
                    "VAIVOX plugin {0}, match protocol v{1}",
                    AssemblyVersion(),
                    MatchProtocolVersion),
                "blue");

            try
            {
                using (TcpClient client = new TcpClient(Server, ControlPort))
                using (NetworkStream stream = client.GetStream())
                {
                    vaProxy.WriteToLog("Connected to VAIVOX server", "blue");
                }
            }
            catch (Exception ex)
            {
                vaProxy.WriteToLog($"Failed to connect to VAIVOX server: {ex.Message}", "red");
            }

            StartCommandListener(vaProxy);
        }

        public static void VA_Invoke1(dynamic vaProxy)
        {
            string contextinput = vaProxy.Context;

            try
            {
                using (TcpClient client = new TcpClient(Server, ControlPort))
                using (NetworkStream stream = client.GetStream())
                {
                    switch (contextinput)
                    {
                        case StartVaivoxRecordingContext:
                            {
                                SendControlCommand(stream, "start");
                                vaProxy.WriteToLog("Start VAIVOX recording", "grey");
                                break;
                            }

                        case StopVaivoxRecordingContext:
                            {
                                SendControlCommand(stream, "stop");
                                vaProxy.WriteToLog("Stop VAIVOX recording", "grey");
                                break;
                            }

                        default:
                            {
                                vaProxy.WriteToLog($"Unknown VAIVOX plugin context: {contextinput}", "orange");
                                break;
                            }
                    }
                }
            }
            catch (Exception ex)
            {
                vaProxy.WriteToLog($"VAIVOX server command error: {ex.Message}", "red");
            }
        }

        public static void VA_Exit1(dynamic vaProxy)
        {
            _isRunning = false;
            try
            {
                if (_listener != null)
                {
                    _listener.Stop();
                    _listener = null;
                }
            }
            catch (ObjectDisposedException)
            {
                // Listener is already closed; VoiceAttack exit should not tear down VAIVOX.
            }
        }

        private static void SendControlCommand(NetworkStream stream, string command)
        {
            byte[] data = Encoding.ASCII.GetBytes(command);
            stream.Write(data, 0, data.Length);
        }

        // ---------------------------------------------------------------------
        // Return channel (ADR-0006). Pure, vaProxy-free logic — unit-tested in
        // plugin/VaivoxVAPlugin.Tests against the shared golden vectors
        // (tests/contract/match_protocol_vectors.json), so the C# reply is
        // guaranteed byte-identical to the Python build_reply (protocol.py).
        // ---------------------------------------------------------------------

        /// <summary>
        /// The wire-protocol version emitted in the <c>"v"</c> field of every reply
        /// (matches <c>MATCH_PROTOCOL_VERSION</c> in protocol.py).
        /// </summary>
        public const int MatchProtocolVersion = 1;

        /// <summary>
        /// Serialize a match outcome to the reference reply bytes.
        ///
        /// Reproduces, byte-for-byte, the Python reference serialization in
        /// <c>protocol.py::build_reply</c>: a compact (no inter-token whitespace),
        /// single-line UTF-8 JSON object with the stable key order
        /// <c>v</c>, <c>matched</c>, <c>resolved_command</c>, terminated by a single
        /// <c>\n</c> (LF). <c>resolved_command</c> is the literal <c>null</c> when it
        /// is null. Strings are emitted with <c>ensure_ascii=False</c> semantics
        /// (raw UTF-8, no <c>\uXXXX</c> escaping of non-ASCII) and minimal JSON
        /// escaping of <c>"</c>, <c>\</c>, and the C0 control characters.
        ///
        /// The string is built by hand on purpose: a general-purpose JSON serializer
        /// might reorder keys, insert spaces, or escape differently, which would
        /// break the byte-identical contract.
        /// </summary>
        public static string BuildReply(bool matched, string resolvedCommand)
        {
            var sb = new StringBuilder();
            sb.Append("{\"v\":");
            sb.Append(MatchProtocolVersion.ToString(CultureInfo.InvariantCulture));
            sb.Append(",\"matched\":");
            sb.Append(matched ? "true" : "false");
            sb.Append(",\"resolved_command\":");
            if (resolvedCommand == null)
            {
                sb.Append("null");
            }
            else
            {
                AppendJsonString(sb, resolvedCommand);
            }
            sb.Append("}\n");
            return sb.ToString();
        }

        /// <summary>
        /// Append <paramref name="value"/> as a JSON string literal, matching
        /// Python's <c>json.dumps(..., ensure_ascii=False)</c>: wrap in double
        /// quotes, escape <c>"</c> and <c>\</c>, use the short escapes for the
        /// control characters that have them (<c>\b \t \n \f \r</c>), emit the
        /// remaining C0 controls (U+0000–U+001F) as <c>\u00XX</c>, and pass every
        /// other character (including all non-ASCII) through untouched as raw UTF-8.
        /// </summary>
        private static void AppendJsonString(StringBuilder sb, string value)
        {
            sb.Append('"');
            foreach (char c in value)
            {
                switch (c)
                {
                    case '"':
                        sb.Append("\\\"");
                        break;
                    case '\\':
                        sb.Append("\\\\");
                        break;
                    case '\b':
                        sb.Append("\\b");
                        break;
                    case '\t':
                        sb.Append("\\t");
                        break;
                    case '\n':
                        sb.Append("\\n");
                        break;
                    case '\f':
                        sb.Append("\\f");
                        break;
                    case '\r':
                        sb.Append("\\r");
                        break;
                    default:
                        if (c < 0x20)
                        {
                            sb.Append("\\u");
                            sb.Append(((int)c).ToString("x4", CultureInfo.InvariantCulture));
                        }
                        else
                        {
                            sb.Append(c);
                        }
                        break;
                }
            }
            sb.Append('"');
        }

        /// <summary>
        /// Decide the match outcome for <paramref name="text"/>: if the probe reports
        /// the command exists, execute it and return matched=true with the text as the
        /// resolved command; otherwise return matched=false with a null resolved
        /// command. <c>Execute</c> is called only when <c>Exists</c> is true.
        /// </summary>
        public static MatchResult Decide(ICommandProbe probe, string text)
        {
            if (probe.Exists(text))
            {
                probe.Execute(text);
                return new MatchResult(true, text);
            }

            return new MatchResult(false, null);
        }

        /// <summary>
        /// Real <see cref="ICommandProbe"/> backed by VoiceAttack's
        /// <c>vaProxy.Command</c> surface. <c>Execute</c> is <b>deferred</b>: it records
        /// that the command should run but does not call into VoiceAttack yet, so the
        /// handler can send the match reply on the socket <i>before</i> the (potentially
        /// slow) in-game radio call runs (v1's low-latency return-channel ordering,
        /// ADR-0006). The handler flushes the deferred execute via <see cref="RunDeferred"/>
        /// after the reply has been written. All decision logic stays in the testable
        /// <see cref="Decide"/>; only the side effect is deferred.
        /// </summary>
        private sealed class VaProxyCommandProbe : ICommandProbe
        {
            private readonly dynamic _vaProxy;
            private string _deferredExecute;

            public VaProxyCommandProbe(dynamic vaProxy)
            {
                _vaProxy = vaProxy;
            }

            public bool Exists(string text)
            {
                return _vaProxy.Command.Exists(text);
            }

            public void Execute(string text)
            {
                // Defer the real dispatch so the reply goes out first (see class docs).
                _deferredExecute = text;
            }

            /// <summary>
            /// Run the dispatch that <see cref="Execute"/> deferred, if any. Called by the
            /// handler after the match reply has been written to the socket.
            /// </summary>
            public void RunDeferred()
            {
                // WaitForReturn must stay FALSE: the accept loop is serial, so blocking
                // here until the (potentially multi-second) in-game radio call finishes
                // would starve the next command's connection past the VAIVOX sink's reply
                // deadline — its reply degrades to unknown parity while the command still
                // fires later. Fire-and-forget keeps the return channel responsive for
                // back-to-back commands.
                if (_deferredExecute != null)
                {
                    _vaProxy.Command.Execute(_deferredExecute, false, true);
                    _deferredExecute = null;
                }
            }
        }

        /// <summary>
        /// Per-connection deadline covering the whole read of one command. A local process
        /// that connects to the listener port and never sends a complete command must not
        /// wedge the serial handler forever (the accept loop handles one connection at a
        /// time), so the connection is dropped — without executing — when this expires.
        /// </summary>
        private static readonly TimeSpan CommandReadDeadline = TimeSpan.FromSeconds(2);

        private const int ReadChunkBytes = 1024;

        private static async Task StartCommandListener(dynamic vaProxy)
        {
            vaProxy.WriteToLog($"Starting VAIVOX listener on {ListenerPort}", "blue");

            try
            {
                _listener = new TcpListener(IPAddress.Loopback, ListenerPort);
                _listener.Start();
            }
            catch (Exception ex)
            {
                vaProxy.WriteToLog($"Error starting VAIVOX listener: {ex.Message}", "red");
                return;
            }

            vaProxy.WriteToLog("VAIVOX listener started", "blue");

            // The accept loop exits only on a requested stop (VA_Exit1). Per-connection
            // failures and transient accept errors are logged and survived — one bad client
            // must not kill the return channel for the rest of the VoiceAttack session.
            //
            // Handling stays SERIAL (one awaited connection at a time). The wire protocol
            // is one connection per command with the one-line JSON match reply written on
            // the SAME socket; that serial one-shot pairing is the anti-desync guarantee
            // (a reply can never be attributed to the wrong command) — do not parallelize
            // it and do not change the framing.
            while (_isRunning)
            {
                TcpClient client = null;
                try
                {
                    client = await _listener.AcceptTcpClientAsync();
                }
                catch (ObjectDisposedException)
                {
                    // Stop() (VA_Exit1) disposes the listener. If it somehow died while
                    // running, accepting can never succeed again either — exit, loudly.
                    if (_isRunning)
                    {
                        vaProxy.WriteToLog("VAIVOX listener socket closed; listener stopped", "red");
                    }

                    break;
                }
                catch (Exception ex)
                {
                    if (!_isRunning)
                    {
                        break;
                    }

                    // Transient accept failure while running: log, breathe, keep accepting.
                    vaProxy.WriteToLog($"VAIVOX listener accept error: {ex.Message}", "red");
                    await Task.Delay(250);
                }

                if (client == null)
                {
                    continue;
                }

                try
                {
                    await HandleVaivoxCommand(vaProxy, client);
                }
                catch (Exception ex)
                {
                    // HandleVaivoxCommand guards its own I/O; this is a last-resort net so
                    // one poisoned connection cannot take down the accept loop.
                    vaProxy.WriteToLog($"VAIVOX command handler error: {ex.Message}", "red");
                }
            }
        }

        /// <summary>
        /// Read one command from <paramref name="stream"/> under
        /// <see cref="CommandReadDeadline"/>. Returns the decoded command text, the empty
        /// string for a clean zero-byte connection, or <c>null</c> on overflow (over the
        /// <see cref="CommandLineAccumulator.DefaultMaxBytes"/> cap — the caller must close
        /// without executing). Throws <see cref="OperationCanceledException"/> when the
        /// deadline expires before a complete command arrives.
        ///
        /// Framing: a newline or EOF terminates the message, but the VAIVOX sink's actual
        /// framing sends the whole command in ONE send with NO trailing newline and keeps
        /// the socket open to read the reply on the same connection — so after each chunk,
        /// when no more bytes are buffered (<see cref="NetworkStream.DataAvailable"/>), the
        /// message is treated as complete. On loopback the sink's single send lands in the
        /// receive buffer at once, so a command larger than one read chunk is reassembled
        /// without adding latency to the common small-command case.
        /// </summary>
        private static async Task<string> ReadCommandMessage(NetworkStream stream)
        {
            CommandLineAccumulator accumulator = new CommandLineAccumulator();
            byte[] chunk = new byte[ReadChunkBytes];

            using (CancellationTokenSource deadline = new CancellationTokenSource(CommandReadDeadline))
            {
                while (true)
                {
                    int bytesRead = await stream.ReadAsync(
                        chunk.AsMemory(0, chunk.Length), deadline.Token);
                    if (bytesRead == 0)
                    {
                        // EOF: whatever arrived (possibly nothing) is the whole message.
                        return accumulator.GetText();
                    }

                    AccumulationState state = accumulator.Feed(chunk, bytesRead);
                    if (state == AccumulationState.Overflowed)
                    {
                        return null;
                    }

                    if (state == AccumulationState.Complete || !stream.DataAvailable)
                    {
                        return accumulator.GetText();
                    }
                }
            }
        }

        private static async Task HandleVaivoxCommand(dynamic vaProxy, TcpClient client)
        {
            await Task.Yield();

            using (client)
            using (NetworkStream stream = client.GetStream())
            {
                string receivedMessage;
                try
                {
                    receivedMessage = await ReadCommandMessage(stream);
                }
                catch (OperationCanceledException)
                {
                    // Mute or dripping client: the per-connection deadline expired before a
                    // complete command arrived. Drop the connection without executing so a
                    // silent local connector can never block the channel until a
                    // VoiceAttack restart.
                    vaProxy.WriteToLog(
                        $"VAIVOX command read timed out after {CommandReadDeadline.TotalSeconds:0.#}s; connection dropped",
                        "orange");
                    return;
                }
                catch (Exception ex)
                {
                    vaProxy.WriteToLog($"Error reading command: {ex.Message}", "red");
                    return;
                }

                if (receivedMessage == null)
                {
                    // Over the hard cap: close without executing and without replying (the
                    // VAIVOX sink treats EOF as unknown parity, never as a match).
                    vaProxy.WriteToLog(
                        $"VAIVOX command exceeded {CommandLineAccumulator.DefaultMaxBytes} bytes; connection dropped without executing",
                        "orange");
                    return;
                }

                if (receivedMessage.Length == 0)
                {
                    // Connected-then-closed peer (e.g. a port probe): nothing to match.
                    return;
                }

                try
                {
                    vaProxy.WriteToLog($"Received VAIVOX command: '{receivedMessage}'", "grey");

                    // ADR-0006 return channel: decide the match, reply on the SAME socket,
                    // THEN run the dispatch. Decide() drives the (testable) ICommandProbe;
                    // the real probe defers Command.Execute so the reply round-trip stays
                    // off the (potentially slow) in-game radio call and the server learns
                    // the outcome with negligible latency (v1 ordering preserved). The
                    // resolved value is the submitted profile phrase, including canonical
                    // VAICOM `Action ...` aliases.
                    VaProxyCommandProbe probe = new VaProxyCommandProbe(vaProxy);
                    MatchResult result = Decide(probe, receivedMessage);

                    // Return channel (ADR-0006): reply on the same connection with the
                    // match outcome BEFORE dispatching. Best-effort — an old app that does
                    // not read the reply makes this Write hit a broken pipe; tolerate it
                    // (compat matrix) so the plugin keeps working against any app version.
                    try
                    {
                        byte[] reply = Encoding.UTF8.GetBytes(
                            BuildReply(result.Matched, result.ResolvedCommand));
                        await stream.WriteAsync(reply, 0, reply.Length);
                        await stream.FlushAsync();
                    }
                    catch (Exception writeEx)
                    {
                        // Broken pipe / connection reset by an old (non-reading) app.
                        vaProxy.WriteToLog(
                            $"Match reply not delivered (old app?): {writeEx.Message}", "grey");
                    }

                    if (result.Matched)
                    {
                        probe.RunDeferred();
                        vaProxy.WriteToLog($"Executed command '{receivedMessage}'", "green");
                    }
                    else
                    {
                        vaProxy.WriteToLog($"Command '{receivedMessage}' not found", "orange");
                    }
                }
                catch (Exception ex)
                {
                    vaProxy.WriteToLog($"Error handling command: {ex.Message}", "red");
                }
            }
        }
    }
}
