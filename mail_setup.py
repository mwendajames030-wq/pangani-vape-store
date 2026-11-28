"""Prove email delivery works, before any customer touches the site.

    python mail_setup.py you@example.com

Reads the same environment variables the app uses. Prints exactly what it
tried and what the mail server said, so a failure is diagnosable.
"""
import os
import socket
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import app as A


def banner(title):
    print("\n== {} ==".format(title))


def main():
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    to = sys.argv[1].strip()

    banner("configuration")
    print("from      :", A.MAIL_FROM)
    print("reply-to  :", A.MAIL_REPLY_TO)
    print("provider  :", "Resend API" if A.RESEND_API_KEY else
          "SMTP {}:{}".format(A.SMTP_HOST, A.SMTP_PORT) if (A.SMTP_HOST and A.SMTP_USER)
          else "NONE CONFIGURED")
    print("channel   :", A.VERIFY_CHANNEL)
    print("enforcing :", A.REQUIRE_VERIFICATION)

    if not (A.RESEND_API_KEY or (A.SMTP_HOST and A.SMTP_USER)):
        print("\nNo email provider is configured, so nothing can be sent.")
        print("Set RESEND_API_KEY or the PANGA_SMTP_* variables and run again.")
        return 1

    if A.SMTP_HOST and A.SMTP_USER:
        banner("reachability")
        for port in (A.SMTP_PORT,):
            try:
                with socket.create_connection((A.SMTP_HOST, port), timeout=10):
                    print("{}:{} reachable".format(A.SMTP_HOST, port))
            except Exception as exc:
                print("{}:{} NOT reachable — {}".format(A.SMTP_HOST, port, exc))
                return 1

    banner("sending test code")
    subject, text, html = A.build_verification_email("123456", "Test")
    try:
        if A.RESEND_API_KEY:
            A._resend_send(to, subject, text, html)
        else:
            A._smtp_send(to, subject, text, html)
    except Exception as exc:
        print("FAILED:", type(exc).__name__, exc)
        return 1

    print("sent to", to)
    print("Check the inbox — if it lands in spam, add SPF/DKIM for",
          A.MAIL_FROM.split("@")[-1], "at your provider.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
