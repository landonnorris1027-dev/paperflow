exec(open(__file__.replace('last.py','fix.py'),encoding='utf-8-sig').read().split("edit(root+")[0])
edit(root+'core/agent_runner.py',('        valid_images: list[AgentImageAttachment] = []','        valid_images: list[AgentImageAttachment] = []\n        encoded_images: list[str] = []'),('                image_parts.append(', '                encoded_images.append(b64)\n                image_parts.append('),('''                for part in image_parts:
                    url = str(dict(part["image_url"])["url"])  # type: ignore[call-overload]
                    delta = delta.replace(url.partition(",")[2], "[redacted-image-data]")''','''                for encoded in encoded_images:
                    delta = delta.replace(encoded, "[redacted-image-data]")'''))
edit('tests/test_stability_four.py',(' {secret_key} data:image/png;base64,AAAA',' {secret_key} "\n        "data:image/png;base64,AAAA'))
