param(
    [string]$Mode = "device",
    [uint32]$TargetPid = 0
)

[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$ProgressPreference = 'SilentlyContinue'

$cs = @'
using System;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Threading;

public static class WasapiLoopbackStream {
    private const string VIRTUAL_AUDIO_DEVICE_PROCESS_LOOPBACK = "VAD\\Process_Loopback";
    private static readonly Guid IID_IAudioClient = new Guid("1CB9AD4C-DBFA-4c32-B178-C2F568A703B2");
    private static readonly Guid IID_IAudioCaptureClient = new Guid("C8ADBD64-E71E-48a0-A4DE-185C395CD317");

    [DllImport("Mmdevapi.dll", ExactSpelling = true, PreserveSig = true)]
    private static extern int ActivateAudioInterfaceAsync(
        [MarshalAs(UnmanagedType.LPWStr)] string deviceInterfacePath,
        [In] ref Guid riid,
        IntPtr activationParams,
        IActivateAudioInterfaceCompletionHandler completionHandler,
        out IActivateAudioInterfaceAsyncOperation activationOperation);

    [ComImport, Guid("BCDE0395-E52F-467C-8E3D-C4579291692E")]
    private class MMDeviceEnumerator {}

    [ComImport, Guid("94ea2b94-e9cc-49e0-c0ff-ee64ca8f5b90"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    private interface IAgileObject {}

    [Guid("A95664D2-9614-4F35-A746-DE8DB63617E6"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    private interface IMMDeviceEnumerator {
        int NotImpl1();
        [PreserveSig] int GetDefaultAudioEndpoint(int dataFlow, int role, out IMMDevice ppDevice);
    }

    [Guid("D666063F-1587-4E43-81F1-B948E807363F"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    private interface IMMDevice {
        [PreserveSig] int Activate(ref Guid iid, int dwClsCtx, IntPtr pActivationParams, [MarshalAs(UnmanagedType.IUnknown)] out object ppInterface);
    }

    [ComImport, Guid("41D949AB-9862-444A-80F6-C261334DA5EB"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    private interface IActivateAudioInterfaceCompletionHandler {
        [PreserveSig] int ActivateCompleted(IActivateAudioInterfaceAsyncOperation activateOperation);
    }

    [ComImport, Guid("72A22D78-CDE4-431D-B8CC-843A71199B6D"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    private interface IActivateAudioInterfaceAsyncOperation {
        [PreserveSig] int GetActivateResult(out int activateResult, [MarshalAs(UnmanagedType.IUnknown)] out object activatedInterface);
    }

    [Guid("1CB9AD4C-DBFA-4c32-B178-C2F568A703B2"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    private interface IAudioClient {
        [PreserveSig] int Initialize(int ShareMode, uint StreamFlags, long hnsBufferDuration, long hnsPeriodicity, IntPtr pFormat, IntPtr AudioSessionGuid);
        [PreserveSig] int GetBufferSize(out uint pNumBufferFrames);
        [PreserveSig] int GetStreamLatency(out long phnsLatency);
        [PreserveSig] int GetCurrentPadding(out uint pNumPaddingFrames);
        [PreserveSig] int IsFormatSupported(int ShareMode, IntPtr pFormat, out IntPtr ppClosestMatch);
        [PreserveSig] int GetMixFormat(out IntPtr ppDeviceFormat);
        [PreserveSig] int GetDevicePeriod(out long phnsDefaultDevicePeriod, out long phnsMinimumDevicePeriod);
        [PreserveSig] int Start();
        [PreserveSig] int Stop();
        [PreserveSig] int Reset();
        [PreserveSig] int SetEventHandle(IntPtr eventHandle);
        [PreserveSig] int GetService(ref Guid riid, [MarshalAs(UnmanagedType.IUnknown)] out object ppv);
    }

    [Guid("C8ADBD64-E71E-48a0-A4DE-185C395CD317"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    private interface IAudioCaptureClient {
        [PreserveSig] int GetBuffer(out IntPtr ppData, out uint pNumFramesToRead, out uint pdwFlags, out ulong pu64DevicePosition, out ulong pu64QPCPosition);
        [PreserveSig] int ReleaseBuffer(uint NumFramesRead);
        [PreserveSig] int GetNextPacketSize(out uint pNumFramesInNextPacket);
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct AUDIOCLIENT_PROCESS_LOOPBACK_PARAMS {
        public uint TargetProcessId;
        public uint ProcessLoopbackMode;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct AUDIOCLIENT_ACTIVATION_PARAMS {
        public uint ActivationType;
        public AUDIOCLIENT_PROCESS_LOOPBACK_PARAMS ProcessLoopbackParams;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct PROPVARIANT_BLOB {
        public ushort vt;
        public ushort wReserved1;
        public ushort wReserved2;
        public ushort wReserved3;
        public uint cbSize;
        public IntPtr pBlobData;
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct WAVEFORMATEX {
        public ushort wFormatTag;
        public ushort nChannels;
        public uint nSamplesPerSec;
        public uint nAvgBytesPerSec;
        public ushort nBlockAlign;
        public ushort wBitsPerSample;
        public ushort cbSize;
    }

    private class Handler : IActivateAudioInterfaceCompletionHandler, IAgileObject {
        public ManualResetEventSlim Done = new ManualResetEventSlim(false);
        public int ResultHr;
        public object Activated;
        public int ActivateCompleted(IActivateAudioInterfaceAsyncOperation op) {
            op.GetActivateResult(out ResultHr, out Activated);
            Done.Set();
            return 0;
        }
    }

    private static IAudioClient TryProcessLoopback(uint pid, bool exclude) {
        if (pid == 0) return null;
        var actParams = new AUDIOCLIENT_ACTIVATION_PARAMS {
            ActivationType = 1,
            ProcessLoopbackParams = new AUDIOCLIENT_PROCESS_LOOPBACK_PARAMS {
                TargetProcessId = pid,
                ProcessLoopbackMode = exclude ? 1u : 0u
            }
        };
        IntPtr blobPtr = Marshal.AllocHGlobal(Marshal.SizeOf(actParams));
        IntPtr pvPtr = IntPtr.Zero;
        try {
            Marshal.StructureToPtr(actParams, blobPtr, false);
            var pv = new PROPVARIANT_BLOB {
                vt = 65,
                cbSize = (uint)Marshal.SizeOf(actParams),
                pBlobData = blobPtr
            };
            pvPtr = Marshal.AllocHGlobal(Marshal.SizeOf(pv));
            Marshal.StructureToPtr(pv, pvPtr, false);
            var handler = new Handler();
            IActivateAudioInterfaceAsyncOperation op;
            Guid iid = IID_IAudioClient;
            int hr = ActivateAudioInterfaceAsync(VIRTUAL_AUDIO_DEVICE_PROCESS_LOOPBACK, ref iid, pvPtr, handler, out op);
            if (hr != 0 || !handler.Done.Wait(2000) || handler.ResultHr != 0) return null;
            return (IAudioClient)handler.Activated;
        } catch {
            return null;
        } finally {
            if (pvPtr != IntPtr.Zero) Marshal.FreeHGlobal(pvPtr);
            Marshal.FreeHGlobal(blobPtr);
        }
    }

    private static IAudioClient TryDeviceLoopback() {
        try {
            var enumerator = (IMMDeviceEnumerator)(new MMDeviceEnumerator());
            IMMDevice dev;
            if (enumerator.GetDefaultAudioEndpoint(0, 1, out dev) != 0) return null;
            Guid iid = IID_IAudioClient;
            object obj;
            if (dev.Activate(ref iid, 23, IntPtr.Zero, out obj) != 0) return null;
            return (IAudioClient)obj;
        } catch {
            return null;
        }
    }

    public static void Run(string reqMode, uint pid) {
        var t = new Thread(() => {
            IAudioClient client = null;
            string actualMode = "unavailable";
            if (reqMode == "include" && pid > 0) {
                client = TryProcessLoopback(pid, false);
                if (client != null) actualMode = "process_include";
            } else if (reqMode == "exclude" && pid > 0) {
                client = TryProcessLoopback(pid, true);
                if (client != null) actualMode = "process_exclude";
            }
            if (client == null && reqMode == "device") {
                client = TryDeviceLoopback();
                if (client != null) actualMode = "device_loopback";
            }
            if (client == null) {
                Console.Out.WriteLine("{\"ready\":false,\"error\":\"無法建立指定範圍的音訊擷取，已停用聲音\"}");
                Console.Out.Flush();
                return;
            }

            IntPtr fmtPtr = IntPtr.Zero;
            try {
                var fmt = new WAVEFORMATEX {
                    wFormatTag = 1, nChannels = 1, nSamplesPerSec = 16000,
                    wBitsPerSample = 16, nBlockAlign = 2, nAvgBytesPerSec = 32000, cbSize = 0
                };
                fmtPtr = Marshal.AllocHGlobal(Marshal.SizeOf(fmt));
                Marshal.StructureToPtr(fmt, fmtPtr, false);
                // LOOPBACK | AUTOCONVERTPCM | SRC_DEFAULT_QUALITY
                uint flags = 0x00020000u | 0x80000000u | 0x08000000u;
                int hr = client.Initialize(0, flags, 2000000, 0, fmtPtr, IntPtr.Zero);
                if (hr != 0) {
                    Console.Out.WriteLine("{\"ready\":false,\"error\":\"WASAPI Initialize 失敗 (0x" + hr.ToString("X8") + ")\"}");
                    Console.Out.Flush();
                    return;
                }
                object capObj;
                Guid iidCap = IID_IAudioCaptureClient;
                hr = client.GetService(ref iidCap, out capObj);
                if (hr != 0) {
                    Console.Out.WriteLine("{\"ready\":false,\"error\":\"WASAPI GetService 失敗\"}");
                    Console.Out.Flush();
                    return;
                }
                var cap = (IAudioCaptureClient)capObj;
                hr = client.Start();
                if (hr != 0) {
                    Console.Out.WriteLine("{\"ready\":false,\"error\":\"WASAPI Start 失敗\"}");
                    Console.Out.Flush();
                    return;
                }

                Console.Out.WriteLine("{\"ready\":true,\"mode\":\"" + actualMode + "\",\"rate\":16000}");
                Console.Out.Flush();

                var accum = new MemoryStream(8192);
                byte[] scratch = new byte[0];
                byte[] silence = new byte[3200];
                var sw = Stopwatch.StartNew();
                while (true) {
                    Thread.Sleep(50);
                    uint pkt = 0;
                    int gotBytes = 0;
                    while (cap.GetNextPacketSize(out pkt) == 0 && pkt > 0) {
                        IntPtr data; uint frames, dflags; ulong devPos, qpc;
                        if (cap.GetBuffer(out data, out frames, out dflags, out devPos, out qpc) != 0) break;
                        int nbytes = (int)frames * 2;
                        gotBytes += nbytes;
                        if ((dflags & 2u) != 0) {
                            int left = nbytes;
                            while (left > 0) {
                                int step = Math.Min(left, silence.Length);
                                accum.Write(silence, 0, step);
                                left -= step;
                            }
                        } else if (nbytes > 0) {
                            if (scratch.Length < nbytes) scratch = new byte[nbytes];
                            Marshal.Copy(data, scratch, 0, nbytes);
                            accum.Write(scratch, 0, nbytes);
                        }
                        cap.ReleaseBuffer(frames);
                    }
                    if (gotBytes == 0 && sw.ElapsedMilliseconds >= 250 && accum.Length == 0) {
                        int pad = 8000;
                        while (pad > 0) {
                            int step = Math.Min(pad, silence.Length);
                            accum.Write(silence, 0, step);
                            pad -= step;
                        }
                    }
                    if (accum.Length >= 8000) {
                        byte[] chunk = accum.ToArray();
                        accum.SetLength(0);
                        sw.Restart();
                        Console.Out.WriteLine(Convert.ToBase64String(chunk));
                        Console.Out.Flush();
                    }
                }
            } catch {
                // Pipe closed or device removed -> exit cleanly.
            } finally {
                try { client.Stop(); } catch {}
                if (fmtPtr != IntPtr.Zero) Marshal.FreeHGlobal(fmtPtr);
            }
        });
        t.SetApartmentState(ApartmentState.MTA);
        t.Start();
        t.Join();
    }
}
'@

Add-Type -TypeDefinition $cs
[WasapiLoopbackStream]::Run($Mode, $TargetPid)
