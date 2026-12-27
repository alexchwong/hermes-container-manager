// Disposable native loopback process. Real command lines, accepted sockets and restarts.
using System;
using System.IO;
using System.Diagnostics;
using System.Net;
using System.Net.Sockets;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;

public class WindowsServerFixture {
    static bool ollama, authenticated;
    static string modelPath;

    [DllImport("kernel32.dll", SetLastError = true)]
    static extern bool SetHandleInformation(IntPtr handle, uint mask, uint flags);

    // The worker survives the parent but must not keep its port open.
    static void ParentOnly(Socket socket) {
        const uint HANDLE_FLAG_INHERIT = 1;
        if (!SetHandleInformation(socket.Handle, HANDLE_FLAG_INHERIT, 0))
            throw new System.ComponentModel.Win32Exception(Marshal.GetLastWin32Error());
    }

    static string Get(string path) {
        if (ollama) {
            switch (path) {
                case "/api/version": return @"{""version"":""0.40.26""}";
                case "/api/status": return @"{""cloud"":{""disabled"":true}}";
                case "/api/tags": return @"{""models"":[{""model"":""small:7b"",""name"":""small:7b"",""details"":{""format"":""gguf""}},
                    {""model"":""remote"",""name"":""remote"",""remote_host"":""synthetic"",""details"":{""format"":""gguf""}}]}";
                case "/v1/models": return @"{""data"":[{""id"":""small:7b""},{""id"":""remote""}]}";
            }
        } else {
            if (path == "/v1/models") return @"{""data"":[{""id"":""same:7b""}]}";
            if (path == "/models" && modelPath != null)
                return @"{""data"":[{""id"":""same:7b"",""path"":""" + modelPath.Replace(@"\", @"\\") +
                       @""",""status"":{""value"":""unloaded""}}]}";
        }
        return null;
    }

    static void Serve(object socket) {
        using (TcpClient client = (TcpClient)socket) {
            client.ReceiveTimeout = 15000;
            try {
                NetworkStream stream = client.GetStream();
                using (StreamReader reader = new StreamReader(stream, Encoding.ASCII)) {
                    string line = reader.ReadLine();
                    if (line == null) return;
                    string[] request = line.Split(' ');
                    int length = 0;
                    bool allowed = !authenticated;
                    while (!String.IsNullOrEmpty(line = reader.ReadLine())) {
                        if (line.StartsWith("Content-Length: ", StringComparison.OrdinalIgnoreCase) &&
                            !Int32.TryParse(line.Substring(16), out length)) return;
                        if (line == "Authorization: Bearer synthetic:test-token+01=") allowed = true;
                    }
                    if (length < 0 || length > 4096 || request.Length != 3) return;
                    char[] input = new char[length];
                    if (reader.ReadBlock(input, 0, length) != length) return;
                    string body = null;
                    if (allowed && request[0] == "GET") body = Get(request[1]);
                    if (allowed && request[0] == "POST" && request[1] == "/v1/embeddings") {
                        string model = ollama ? (new String(input).Contains("\"remote\"") ? "remote" : "small:7b") : "same:7b";
                        if (!new String(input).Contains("\"" + model + "\"")) return;
                        string marker = Environment.GetEnvironmentVariable("HCM_TEST_WORKER");
                        if (ollama && marker != null && !File.Exists(marker)) {
                            var start = new ProcessStartInfo(Process.GetCurrentProcess().MainModule.FileName, "worker");
                            start.UseShellExecute = false;
                            start.RedirectStandardOutput = true;
                            start.RedirectStandardInput = true;
                            start.RedirectStandardError = true;
                            using (var worker = Process.Start(start)) {
                                File.WriteAllText(marker, worker.Id.ToString());
                            }
                        }
                        Console.WriteLine(model);
                        body = @"{""data"":[{""embedding"":[0.5]}]}";
                    }
                    string status = !allowed ? "401 Unauthorized" : body == null ? "404 Not Found" : "200 OK";
                    byte[] data = Encoding.UTF8.GetBytes(body ?? "{}");
                    byte[] headers = Encoding.ASCII.GetBytes("HTTP/1.1 " + status + "\r\nContent-Type: application/json\r\nContent-Length: " +
                                                             data.Length + "\r\nConnection: close\r\n\r\n");
                    stream.Write(headers, 0, headers.Length);
                    stream.Write(data, 0, data.Length);
                }
            } catch (IOException) { } // Peer inspection may close without sending a request.
        }
    }

    public static void Main(string[] args) {
        if (args[0] == "worker") {
            string done = Environment.GetEnvironmentVariable("HCM_TEST_WORKER") + ".done";
            for (int i = 0; i < 3000 && !File.Exists(done); ++i) Thread.Sleep(100);
            return;
        }
        ollama = args[0] == "serve";
        authenticated = Array.IndexOf(args, "--api-key") >= 0;
        int directory = Array.IndexOf(args, "--models-dir");
        if (directory >= 0) modelPath = Path.Combine(args[directory + 1], "cold.gguf");
        int port = Int32.Parse(ollama ? Environment.GetEnvironmentVariable("OLLAMA_HOST").Split(':')[1] :
                               args[Array.IndexOf(args, "--port") + 1]);
        TcpListener listener = new TcpListener(IPAddress.Loopback, port);
        ParentOnly(listener.Server);
        listener.Start();
        Console.WriteLine("ready");
        while (true) {
            TcpClient client = listener.AcceptTcpClient();
            ParentOnly(client.Client);
            ThreadPool.QueueUserWorkItem(Serve, client);
        }
    }
}
