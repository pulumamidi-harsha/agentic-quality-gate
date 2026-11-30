using System.Diagnostics;
using System.Security.Cryptography;

public class Sample {
  private static string apiKey = "csharp_live_api_key_1234567890";

  public void Run(string userCmd) {
    Process.Start(userCmd);
    MD5.Create();
  }
}
