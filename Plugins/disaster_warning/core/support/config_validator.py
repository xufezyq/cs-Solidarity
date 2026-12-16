from typing import Any

from disaster_warning.compat import logger

from ...utils.map_tile_sources import (
    MAP_SOURCE_NAME_TO_ID,
    MAP_TILE_SOURCES,
    normalize_map_source,
)


class ConfigValidator:
    """
    配置校验器
    负责对插件配置进行统一的合法性校验、范围修正和默认值填充。
    """

    @staticmethod
    def validate(config: dict[str, Any]) -> dict[str, Any]:
        """
        执行所有配置校验逻辑
        :param config: 原始配置字典
        :return: 校验并修正后的配置字典
        """
        logger.info("[灾害预警] 正在进行配置校验...")

        # 只校验已有配置块，保持校验和警告的顺序。
        validators = {
            "local_monitoring": ConfigValidator._validate_local_monitoring,
            "websocket_config": ConfigValidator._validate_websocket_config,
            "web_admin": ConfigValidator._validate_web_admin,
            "strategies": ConfigValidator._validate_strategies,
            "earthquake_filters": ConfigValidator._validate_earthquake_filters,
            "weather_config": ConfigValidator._validate_weather_config,
            "debug_config": ConfigValidator._validate_debug_config,
            "target_sessions": ConfigValidator._validate_target_sessions,
            "offline_notification_sessions": lambda sessions: ConfigValidator._validate_target_sessions(
                sessions, key_name="offline_notification_sessions"
            ),
            "admin_users": ConfigValidator._validate_admin_users,
            "message_format": ConfigValidator._validate_message_format,
            "push_frequency_control": ConfigValidator._validate_push_frequency,
            "display_timezone": ConfigValidator._validate_timezone,
            "telemetry_config": ConfigValidator._validate_telemetry,
            "data_sources": ConfigValidator._validate_data_sources,
        }
        for key, validate in validators.items():
            if key in config:
                config[key] = validate(config[key])

        # 顶层开关校验
        if "enabled" in config and not isinstance(config["enabled"], bool):
            config["enabled"] = True

        logger.info("[灾害预警] 配置校验完成")
        return config

    @staticmethod
    def _ensure_bool(cfg: dict[str, Any], key: str, default: bool = False):
        """确保配置项为布尔值"""
        if key in cfg and not isinstance(cfg[key], bool):
            logger.warning(
                f"[灾害预警] 配置警告: '{key}' 类型错误 (应为 bool)，已重置为 {default}。"
            )
            cfg[key] = default

    @staticmethod
    def _validate_local_monitoring(cfg: dict[str, Any]) -> dict[str, Any]:
        """校验本地监控配置"""
        if not isinstance(cfg, dict):
            return cfg

        for key, name, lower, upper in (
            ("latitude", "纬度", -90, 90),
            ("longitude", "经度", -180, 180),
            ("intensity_threshold", "烈度阈值", 0, 12),
        ):
            value = cfg.get(key)
            if isinstance(value, (int, float)) and (value < lower or value > upper):
                logger.warning(
                    f"[灾害预警] 配置警告: {name} {value} 超出范围 ({lower}~{upper})，已自动修正。"
                )
                cfg[key] = max(float(lower), min(float(upper), float(value)))

        # 地名校验
        if "place_name" in cfg and not isinstance(cfg["place_name"], str):
            cfg["place_name"] = str(cfg["place_name"])

        # 布尔值校验
        ConfigValidator._ensure_bool(cfg, "enabled", False)
        ConfigValidator._ensure_bool(cfg, "strict_mode", False)

        return cfg

    @staticmethod
    def _limit(cfg, key, label, low, high, *, unit="", integer=False):
        """仅修正数值越界，保留原有整数项对浮点值的处理。"""
        value = cfg.get(key)
        if not isinstance(value, int if integer else (int, float)):
            return
        if value < low:
            limit, reason = low, "过小"
        elif value > high:
            limit, reason = high, "过大"
        else:
            return
        suffix = unit if unit == "MB" else ""
        logger.warning(
            f"[灾害预警] 配置警告: {label} {value}{suffix} {reason}，已修正为 {limit}{unit}。"
        )
        cfg[key] = limit

    @staticmethod
    def _validate_websocket_config(cfg: dict[str, Any]) -> dict[str, Any]:
        """校验 WebSocket 配置"""
        if not isinstance(cfg, dict):
            return cfg

        limit = ConfigValidator._limit
        limit(cfg, "reconnect_interval", "重连间隔", 1, 60, unit=" 秒")
        limit(cfg, "max_reconnect_retries", "最大重连次数", 1, 10, integer=True)
        limit(cfg, "connection_timeout", "连接超时", 5, 120, unit=" 秒")
        limit(cfg, "heartbeat_interval", "心跳间隔", 10, 600, unit=" 秒")
        limit(cfg, "fallback_retry_interval", "兜底重试间隔", 300, 86400, unit=" 秒", integer=True)

        # 兜底重试最大次数
        fallback_count = cfg.get("fallback_retry_max_count")
        if isinstance(fallback_count, int):
            if fallback_count < -1:
                logger.warning(
                    f"[灾害预警] 配置警告: 兜底重试最大次数 {fallback_count} 无效，已修正为 -1 (无限)。"
                )
                cfg["fallback_retry_max_count"] = -1
            elif fallback_count > 100:
                logger.warning(
                    f"[灾害预警] 配置警告: 兜底重试最大次数 {fallback_count} 过大，已修正为 100。"
                )
                cfg["fallback_retry_max_count"] = 100

        # 布尔值校验
        ConfigValidator._ensure_bool(cfg, "fallback_retry_enabled", True)

        return cfg

    @staticmethod
    def _validate_web_admin(cfg: dict[str, Any]) -> dict[str, Any]:
        """校验 Web 管理端配置"""
        if not isinstance(cfg, dict):
            return cfg

        # 端口校验
        port = cfg.get("port")
        if isinstance(port, int):
            if port < 1 or port > 65535:
                logger.warning(
                    f"[灾害预警] 配置警告: Web端口 {port} 无效，已重置为默认值 8089。"
                )
                cfg["port"] = 8089
            elif port < 1024:
                logger.warning(
                    f"[灾害预警] 配置提示: Web端口 {port} 为特权端口，请确保有足够权限。"
                )

        # Host 校验
        if "host" in cfg and not isinstance(cfg["host"], str):
            logger.warning(
                "[灾害预警] 配置警告: Web Host 类型错误，已重置为 '0.0.0.0'。"
            )
            cfg["host"] = "0.0.0.0"

        # 布尔值校验
        ConfigValidator._ensure_bool(cfg, "enabled", False)

        return cfg

    @staticmethod
    def _validate_strategies(cfg: dict[str, Any]) -> dict[str, Any]:
        """校验策略配置"""
        if not isinstance(cfg, dict):
            return cfg

        for key, name in (("cenc_fusion", "CENC"), ("cwa_eew_fusion", "CWA EEW")):
            strategy = cfg.get(key, {})
            if isinstance(strategy, dict):
                ConfigValidator._limit(strategy, "timeout", f"{name} 融合策略超时", 1, 60, unit=" 秒")
                ConfigValidator._ensure_bool(strategy, "enabled", True)
                cfg[key] = strategy

        return cfg

    @staticmethod
    def _validate_earthquake_filters(cfg: dict[str, Any]) -> dict[str, Any]:
        """校验地震过滤器配置"""
        if not isinstance(cfg, dict):
            return cfg

        # 1. 关键词过滤器
        keyword_filter = cfg.get("keyword_filter", {})
        if isinstance(keyword_filter, dict):
            if not isinstance(keyword_filter.get("blacklist"), list):
                keyword_filter["blacklist"] = []
            if not isinstance(keyword_filter.get("whitelist"), list):
                keyword_filter["whitelist"] = []
            ConfigValidator._ensure_bool(keyword_filter, "enabled", False)
            cfg["keyword_filter"] = keyword_filter

        for key, name in (
            ("intensity_filter", "烈度"),
            ("scale_filter", "震度"),
            ("magnitude_only_filter", "仅震级"),
            ("global_quake_filter", "GQ"),
        ):
            rule = cfg.get(key, {})
            if not isinstance(rule, dict):
                continue
            fields = [("min_magnitude", "震级", 10, "常规范围")]
            if key == "scale_filter":
                fields.append(("min_scale", "震度", 7, "范围 (0-7)"))
            elif key != "magnitude_only_filter":
                fields.append(("min_intensity", "烈度", 12, "范围"))
            for field, label, upper, scope in fields:
                value = rule.get(field)
                if isinstance(value, (int, float)) and (value < 0 or value > upper):
                    logger.warning(
                        f"[灾害预警] 配置警告: {name}过滤器最小{label} {value} 超出{scope}，已修正。"
                    )
                    rule[field] = max(0.0, min(float(upper), float(value)))
            ConfigValidator._ensure_bool(rule, "enabled", True)
            cfg[key] = rule

        return cfg

    @staticmethod
    def _validate_weather_config(cfg: dict[str, Any]) -> dict[str, Any]:
        """校验气象配置"""
        if not isinstance(cfg, dict):
            return cfg

        # 气象过滤器
        weather_filter = cfg.get("weather_filter", {})
        if isinstance(weather_filter, dict):
            for key in ("keywords", "provinces"):  # 兼容旧版省份过滤
                if key in weather_filter and not isinstance(weather_filter.get(key), list):
                    weather_filter[key] = []

            min_level = weather_filter.get("min_color_level")
            valid_levels = ["白色", "蓝色", "黄色", "橙色", "红色"]
            if min_level and min_level not in valid_levels:
                # 仅警告，不强制重置
                logger.warning(
                    f"[灾害预警] 配置警告: 气象预警级别 '{min_level}' 不在标准列表中。"
                )

            ConfigValidator._ensure_bool(weather_filter, "enabled", False)
            cfg["weather_filter"] = weather_filter

        max_len = cfg.get("max_description_length")
        if isinstance(max_len, int) and max_len < 0:
            logger.warning(
                f"[灾害预警] 配置警告: 气象描述长度限制 {max_len} 无效，已修正为 0 (不限制)。"
            )
            cfg["max_description_length"] = 0

        ConfigValidator._ensure_bool(cfg, "enable_weather_icon", True)

        return cfg

    @staticmethod
    def _validate_debug_config(cfg: dict[str, Any]) -> dict[str, Any]:
        """校验调试配置"""
        if not isinstance(cfg, dict):
            return cfg

        limit = ConfigValidator._limit
        limit(cfg, "log_max_size_mb", "日志最大大小", 1, 1024, unit="MB")
        limit(cfg, "log_max_files", "日志保留文件数", 1, 64, integer=True)
        limit(cfg, "wolfx_list_log_max_items", "Wolfx日志条目数", 1, 50, integer=True)

        # 启动静默期
        silence = cfg.get("startup_silence_duration")
        if isinstance(silence, int):
            if silence < 0:
                cfg["startup_silence_duration"] = 0
            elif silence > 3600:
                logger.warning(
                    f"[灾害预警] 配置警告: 启动静默期 {silence} 秒 过长，已修正为 3600 秒。"
                )
                cfg["startup_silence_duration"] = 3600

        # 过滤消息类型列表校验
        if "filtered_message_types" in cfg:
            if not isinstance(cfg["filtered_message_types"], list):
                cfg["filtered_message_types"] = ["heartbeat", "ping", "pong"]
            else:
                # 确保元素都是字符串
                cfg["filtered_message_types"] = [
                    str(x) for x in cfg["filtered_message_types"] if x
                ]

        # 布尔值校验
        ConfigValidator._ensure_bool(cfg, "enable_raw_message_logging", False)
        ConfigValidator._ensure_bool(cfg, "filter_heartbeat_messages", True)
        ConfigValidator._ensure_bool(cfg, "filter_p2p_areas_messages", True)
        ConfigValidator._ensure_bool(cfg, "filter_duplicate_events", True)
        ConfigValidator._ensure_bool(cfg, "filter_connection_status", True)

        return cfg

    @staticmethod
    def _validate_target_sessions(
        sessions: Any, key_name: str = "target_sessions"
    ) -> list[str]:
        """校验推送会话列表"""
        if not isinstance(sessions, list):
            logger.warning(
                f"[灾害预警] 配置警告: {key_name} 不是列表，已重置为空列表。"
            )
            return []

        # 过滤非字符串项
        valid_sessions = [s for s in sessions if isinstance(s, str) and s.strip()]
        if len(valid_sessions) != len(sessions):
            logger.warning(
                f"[灾害预警] 配置警告: {key_name} 中包含无效项，已自动过滤。"
            )

        return valid_sessions

    @staticmethod
    def _validate_admin_users(users: Any) -> list[str]:
        """校验管理员列表"""
        if not isinstance(users, list):
            return []

        # 确保都是字符串或数字，并转为字符串
        valid_users = []
        for u in users:
            if isinstance(u, (str, int)) and str(u).strip():
                valid_users.append(str(u))

        return valid_users

    @staticmethod
    def _validate_message_format(cfg: dict[str, Any]) -> dict[str, Any]:
        """校验消息格式配置"""
        if not isinstance(cfg, dict):
            return cfg

        ConfigValidator._limit(cfg, "map_zoom_level", "地图缩放级别", 0, 18, integer=True)

        # 浏览器池大小
        pool_size = cfg.get("browser_pool_size")
        if isinstance(pool_size, int):
            if pool_size < 1:
                logger.warning(
                    f"[灾害预警] 配置警告: 浏览器池大小 {pool_size} 过小，已修正为 1。"
                )
                cfg["browser_pool_size"] = 1
            elif pool_size > 10:
                logger.warning("[灾害预警] 配置警告: 浏览器池大小过大，已限制为 10。")
                cfg["browser_pool_size"] = 10

        # 地图源校验
        map_source = cfg.get("map_source")
        valid_source_ids = set(MAP_TILE_SOURCES.keys())
        valid_source_names = set(MAP_SOURCE_NAME_TO_ID.keys())
        if map_source is not None:
            if not isinstance(map_source, str):
                logger.warning(
                    f"[灾害预警] 配置警告: 地图源类型错误 ({type(map_source).__name__})，已重置为 'PetalMap矢量图亮'。"
                )
                cfg["map_source"] = "PetalMap矢量图亮"
            else:
                normalized_source = normalize_map_source(map_source)
                if (
                    map_source not in valid_source_names
                    and normalized_source not in valid_source_ids
                ):
                    # 仅警告，不强制重置，以支持未来扩展或自定义源
                    logger.warning(
                        f"[灾害预警] 配置警告: 地图源 '{map_source}' 不在标准列表中，请确认是否为自定义源。"
                    )

        # Global Quake 模板校验
        gq_template = cfg.get("global_quake_template")
        valid_templates = ["Aurora", "DarkNight"]
        if gq_template and gq_template not in valid_templates:
            # 仅警告，不强制重置
            logger.warning(
                f"[灾害预警] 配置警告: GQ模板 '{gq_template}' 不在标准列表中，请确认是否为自定义模板。"
            )

        # Playwright 模式校验
        pw_mode = cfg.get("playwright_mode")
        valid_modes = ["local", "remote"]
        if pw_mode and pw_mode not in valid_modes:
            logger.warning(
                f"[灾害预警] 配置警告: Playwright 模式 '{pw_mode}' 无效，已重置为 'local'。"
            )
            cfg["playwright_mode"] = "local"

        # 远程 Playwright 地址校验
        if cfg.get("playwright_mode") == "remote":
            server_url = cfg.get("playwright_server_url")
            if (
                not server_url
                or not isinstance(server_url, str)
                or not server_url.strip()
            ):
                logger.warning(
                    "[灾害预警] 配置警告: 远程 Playwright 模式已启用但未配置服务器地址，已自动切换回 'local' 模式。"
                )
                cfg["playwright_mode"] = "local"
            else:
                # 简单检查 URL 格式
                server_url = server_url.strip()
                if not server_url.startswith(("ws://", "wss://", "http://", "https://")):
                    logger.warning(
                        f"[灾害预警] 配置警告: 远程 Playwright 地址 '{server_url}' 格式可能不正确 (应以 ws://, wss://, http:// 或 https:// 开头)。"
                    )

        # 布尔值校验
        ConfigValidator._ensure_bool(cfg, "include_map", False)
        ConfigValidator._ensure_bool(cfg, "detailed_jma_intensity", False)
        ConfigValidator._ensure_bool(cfg, "use_global_quake_card", False)

        return cfg

    @staticmethod
    def _validate_push_frequency(cfg: dict[str, Any]) -> dict[str, Any]:
        """校验推送频率控制"""
        if not isinstance(cfg, dict):
            return cfg

        # 报数限制校验
        for key, max_val in [
            ("cea_cwa_report_n", 10),
            ("jma_report_n", 20),
            ("gq_report_n", 20),
        ]:
            val = cfg.get(key)
            if isinstance(val, int):
                if val < 1:
                    logger.warning(
                        f"[灾害预警] 配置警告: 推送频率 {key}={val} 过小，已修正为 1。"
                    )
                    cfg[key] = 1
                elif val > max_val:
                    logger.warning(
                        f"[灾害预警] 配置警告: 推送频率 {key}={val} 过大，已修正为 {max_val}。"
                    )
                    cfg[key] = max_val

        # 布尔值校验
        ConfigValidator._ensure_bool(cfg, "final_report_always_push", True)
        ConfigValidator._ensure_bool(cfg, "ignore_non_final_reports", False)

        return cfg

    @staticmethod
    def _validate_timezone(tz: Any) -> str:
        """校验时区配置"""
        if not isinstance(tz, str) or not tz.strip():
            return "UTC+8"
        return tz

    @staticmethod
    def _validate_telemetry(cfg: dict[str, Any]) -> dict[str, Any]:
        """校验遥测配置"""
        if not isinstance(cfg, dict):
            return cfg

        # 确保 enabled 是布尔值
        if "enabled" in cfg and not isinstance(cfg["enabled"], bool):
            cfg["enabled"] = True

        return cfg

    @staticmethod
    def _validate_data_sources(cfg: dict[str, Any]) -> dict[str, Any]:
        """校验数据源配置结构"""
        if not isinstance(cfg, dict):
            return cfg

        # 确保主要分类存在且为字典
        for key in ["fan_studio", "p2p_earthquake", "wolfx", "global_quake"]:
            if key in cfg:
                if not isinstance(cfg[key], dict):
                    logger.warning(
                        f"[灾害预警] 配置警告: 数据源 {key} 格式错误，已重置。"
                    )
                    cfg[key] = {"enabled": True}
                else:
                    # 仅确保 enabled 为 bool，其他字段保持原样以支持扩展（如 API Key 等字符串配置）
                    ConfigValidator._ensure_bool(cfg[key], "enabled", True)

        return cfg
