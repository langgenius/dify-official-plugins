from hashlib import md5


class BaiduTranslateToolBase:
    @staticmethod
    def _translation_text(result: dict) -> str:
        segments = result.get("trans_result")
        if not segments:
            if "error_code" in result:
                return f"{result['error_code']}: {result['error_msg']}"
            raise ValueError("Baidu returned no translation results")
        return "\n".join(segment["dst"] for segment in segments)

    def _get_sign(self, appid, secret, salt, query):
        """
        get baidu translate sign
        """
        # concatenate the string in the order of appid+q+salt+secret
        str = appid + query + salt + secret
        return md5(str.encode("utf-8")).hexdigest()
