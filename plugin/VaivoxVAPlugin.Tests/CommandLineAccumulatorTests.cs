using System;
using System.Text;
using VaivoxServerCommand;
using Xunit;

namespace VaivoxVAPlugin.Tests
{
    /// <summary>
    /// The pure read-assembly logic behind the listener's bounded read loop: accumulate TCP
    /// chunks until a newline, EOF, or the hard byte cap, then decode UTF-8 once. The network
    /// harness itself (per-connection timeout, DataAvailable completion, serial accept loop)
    /// is not CI-testable — its properties are documented in VaivoxVAPlugin.cs — but every
    /// framing decision lives here and is pinned by these tests.
    /// </summary>
    public class CommandLineAccumulatorTests
    {
        private static byte[] Utf8(string text)
        {
            return Encoding.UTF8.GetBytes(text);
        }

        private static AccumulationState Feed(CommandLineAccumulator accumulator, string text)
        {
            byte[] bytes = Utf8(text);
            return accumulator.Feed(bytes, bytes.Length);
        }

        [Fact]
        public void Single_chunk_with_newline_completes_and_frames_without_terminator()
        {
            var accumulator = new CommandLineAccumulator();

            Assert.Equal(AccumulationState.Complete, Feed(accumulator, "Tower, request taxi\n"));
            Assert.Equal("Tower, request taxi", accumulator.GetText());
        }

        [Fact]
        public void Line_split_across_chunks_is_reassembled()
        {
            var accumulator = new CommandLineAccumulator();

            Assert.Equal(AccumulationState.NeedMore, Feed(accumulator, "Tower, requ"));
            Assert.Equal(AccumulationState.NeedMore, Feed(accumulator, "est ta"));
            Assert.Equal(AccumulationState.Complete, Feed(accumulator, "xi\n"));
            Assert.Equal("Tower, request taxi", accumulator.GetText());
        }

        [Fact]
        public void Multibyte_utf8_char_cut_at_chunk_boundary_decodes_intact()
        {
            // "Décollage" — 'é' is 0xC3 0xA9; split the chunks in the middle of it.
            var accumulator = new CommandLineAccumulator();
            byte[] whole = Utf8("Décollage immédiat\n");
            int cut = Array.IndexOf(whole, (byte)0xC3) + 1; // right between 0xC3 and 0xA9

            byte[] first = new byte[cut];
            byte[] second = new byte[whole.Length - cut];
            Array.Copy(whole, 0, first, 0, first.Length);
            Array.Copy(whole, cut, second, 0, second.Length);

            Assert.Equal(AccumulationState.NeedMore, accumulator.Feed(first, first.Length));
            Assert.Equal(AccumulationState.Complete, accumulator.Feed(second, second.Length));
            Assert.Equal("Décollage immédiat", accumulator.GetText());
        }

        [Fact]
        public void Legacy_no_newline_framing_returns_everything_verbatim()
        {
            // The VAIVOX sink sends the command in one send with NO newline; the network
            // loop decides completion (EOF / no more buffered bytes) and reads GetText().
            var accumulator = new CommandLineAccumulator();

            Assert.Equal(AccumulationState.NeedMore, Feed(accumulator, "Ground, Request Taxi "));
            Assert.Equal(AccumulationState.NeedMore, Feed(accumulator, "Clearance please"));
            Assert.Equal("Ground, Request Taxi Clearance please", accumulator.GetText());
        }

        [Fact]
        public void Bytes_after_the_first_newline_are_ignored()
        {
            var accumulator = new CommandLineAccumulator();

            Assert.Equal(AccumulationState.Complete, Feed(accumulator, "RTB\ntrailing garbage"));
            Assert.Equal("RTB", accumulator.GetText());
        }

        [Fact]
        public void Crlf_terminator_strips_the_carriage_return()
        {
            var accumulator = new CommandLineAccumulator();

            Assert.Equal(AccumulationState.Complete, Feed(accumulator, "RTB\r\n"));
            Assert.Equal("RTB", accumulator.GetText());
        }

        [Fact]
        public void Exceeding_the_cap_without_a_newline_overflows()
        {
            var accumulator = new CommandLineAccumulator(8);

            Assert.Equal(AccumulationState.NeedMore, Feed(accumulator, "12345678")); // == cap: OK
            Assert.Equal(AccumulationState.Overflowed, Feed(accumulator, "9"));
        }

        [Fact]
        public void Flood_in_one_oversized_chunk_overflows_immediately()
        {
            var accumulator = new CommandLineAccumulator(8);

            Assert.Equal(AccumulationState.Overflowed, Feed(accumulator, new string('x', 64)));
        }

        [Fact]
        public void Newline_in_the_cap_crossing_chunk_still_completes_when_the_line_fits()
        {
            // Buffer sits just under the cap; the next chunk crosses the raw cap but the
            // framed line itself fits — Complete wins over the raw-size check.
            var accumulator = new CommandLineAccumulator(8);

            Assert.Equal(AccumulationState.NeedMore, Feed(accumulator, "1234567"));
            Assert.Equal(AccumulationState.Complete, Feed(accumulator, "8\nxx"));
            Assert.Equal("12345678", accumulator.GetText());
        }

        [Fact]
        public void A_line_longer_than_the_cap_overflows_even_with_a_newline()
        {
            var accumulator = new CommandLineAccumulator(8);

            Assert.Equal(AccumulationState.Overflowed, Feed(accumulator, "123456789\n"));
        }

        [Fact]
        public void Empty_input_yields_the_empty_string()
        {
            var accumulator = new CommandLineAccumulator();

            Assert.Equal(string.Empty, accumulator.GetText());
        }

        [Fact]
        public void Feed_rejects_null_chunk_and_bad_count()
        {
            var accumulator = new CommandLineAccumulator();

            Assert.Throws<ArgumentNullException>(() => accumulator.Feed(null, 0));
            Assert.Throws<ArgumentOutOfRangeException>(() => accumulator.Feed(new byte[2], 3));
            Assert.Throws<ArgumentOutOfRangeException>(() => accumulator.Feed(new byte[2], -1));
        }

        [Fact]
        public void Constructor_rejects_a_non_positive_cap()
        {
            Assert.Throws<ArgumentOutOfRangeException>(() => new CommandLineAccumulator(0));
            Assert.Throws<ArgumentOutOfRangeException>(() => new CommandLineAccumulator(-1));
        }
    }
}
