"""
Gerenciador automático de slugs para mercados de 5 minutos do BTC na Polymarket
Versão STANDALONE - Não requer pytz, usa apenas biblioteca padrão do Python
"""
from datetime import datetime, timedelta, timezone
from typing import Optional


class SlugManager:
    """Gerencia a geração automática de slugs para mercados BTC de 15 minutos"""
    
    def __init__(self, asset: str = "btc", interval_minutes: int = 15): #corrigido para 15 min
        """
        Inicializa o gerenciador de slugs
        
        Args:
            asset: Ativo a ser monitorado (padrão: "btc")
            interval_minutes: Intervalo em minutos (padrão: 5)
        """
        self.asset = asset.lower()
        self.interval_minutes = interval_minutes
        
        # Eastern Time: EDT (UTC-4) de março a novembro, EST (UTC-5) no inverno
        self.et_offset = self._get_et_offset()
        
        self._current_slug: Optional[str] = None
        self._current_period_start: Optional[datetime] = None
        self._current_period_end: Optional[datetime] = None
    
    @staticmethod
    def _get_et_offset() -> timedelta:
        """Detecta EDT (UTC-4) ou EST (UTC-5) automaticamente."""
        now = datetime.now(timezone.utc)
        year = now.year
        mar1 = datetime(year, 3, 1, tzinfo=timezone.utc)
        dst_start = mar1 + timedelta(days=(6 - mar1.weekday()) % 7 + 7)
        dst_start = dst_start.replace(hour=7)
        nov1 = datetime(year, 11, 1, tzinfo=timezone.utc)
        dst_end = nov1 + timedelta(days=(6 - nov1.weekday()) % 7)
        dst_end = dst_end.replace(hour=6)
        if dst_start <= now < dst_end:
            return timedelta(hours=-4)  # EDT
        return timedelta(hours=-5)      # EST

    def _get_current_et_time(self) -> datetime:
        """Retorna horário atual em Eastern Time com EDT/EST automático."""
        self.et_offset = self._get_et_offset()
        utc_now = datetime.now(timezone.utc)
        return utc_now + self.et_offset
    
    def _datetime_to_unix_timestamp(self, dt: datetime) -> int:
        """
        Converte datetime ET para Unix timestamp correto.
        O datetime ET não tem tzinfo — precisa reattachar antes de converter,
        caso contrário Python trata como UTC e gera timestamp 5h menor.
        """
        et_tz = timezone(self.et_offset)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=et_tz)
        return int(dt.astimezone(timezone.utc).timestamp())
    
    def _generate_slug(self, period_start: datetime) -> str:
        """
        Gera o slug baseado no horário de início do período
        
        Formato: {asset}-updown-{interval}m-{unix_timestamp}
        Exemplo: btc-updown-5m-1770998100
        """
        unix_time = self._datetime_to_unix_timestamp(period_start)
        slug = f"{self.asset}-updown-{self.interval_minutes}m-{unix_time}"
        return slug
    
    def get_current_slug(self) -> str:
        """Usa UTC puro — os timestamps dos slugs da Polymarket são UTC."""
        now_utc = datetime.now(timezone.utc)
        period_start = self._round_to_interval_utc(now_utc)
        period_end = period_start + timedelta(minutes=self.interval_minutes)

        if self._current_period_start != period_start:
            self._current_period_start = period_start
            self._current_period_end = period_end
            self._current_slug = self._generate_slug_utc(period_start)

        return self._current_slug

    def _round_to_interval_utc(self, dt: datetime) -> datetime:
        minutes = (dt.minute // self.interval_minutes) * self.interval_minutes
        return dt.replace(minute=minutes, second=0, microsecond=0, tzinfo=timezone.utc)

    def _generate_slug_utc(self, period_start: datetime) -> str:
        ts = int(period_start.timestamp())
        return f"{self.asset}-updown-{self.interval_minutes}m-{ts}"
    
    def get_next_slug(self) -> str:
        """
        Retorna o slug para o PRÓXIMO período de 5 minutos
        Útil para preparar o sistema antes da mudança
        
        Returns:
            str: Slug do próximo período
        """
        now = self._get_current_et_time()
        current_period_start = self._round_to_interval(now)
        next_period_start = current_period_start + timedelta(minutes=self.interval_minutes)
        
        return self._generate_slug(next_period_start)
    
    def get_time_until_next_period(self) -> int:
        """
        Retorna quantos segundos faltam até o próximo período
        
        Returns:
            int: Segundos até a próxima atualização
        """
        now = self._get_current_et_time()
        current_period_start = self._round_to_interval(now)
        next_period_start = current_period_start + timedelta(minutes=self.interval_minutes)
        
        delta = next_period_start - now
        return int(delta.total_seconds())
    
    def get_period_info(self) -> dict:
        """
        Retorna informações completas sobre o período atual
        
        Returns:
            dict com:
                - slug: slug atual
                - period_start: início do período (datetime)
                - period_end: fim do período (datetime)
                - time_remaining: segundos até o próximo período
                - next_slug: slug do próximo período
        """
        current_slug = self.get_current_slug()
        next_slug = self.get_next_slug()
        time_remaining = self.get_time_until_next_period()
        
        return {
            'slug': current_slug,
            'period_start': self._current_period_start,
            'period_end': self._current_period_end,
            'time_remaining': time_remaining,
            'next_slug': next_slug,
            'asset': self.asset,
            'interval_minutes': self.interval_minutes
        }
    
    def should_update(self) -> bool:
        """
        Verifica se é hora de atualizar para um novo período
        
        Returns:
            bool: True se mudou de período desde a última verificação
        """
        old_slug = self._current_slug
        new_slug = self.get_current_slug()
        return old_slug != new_slug


# Exemplo de uso
if __name__ == "__main__":
    import time
    
    manager = SlugManager(asset="btc", interval_minutes=15)
    
    print("=== TESTE DO SLUG MANAGER ===\n")
    
    # Mostra informações do período atual
    info = manager.get_period_info()
    print(f"Slug Atual: {info['slug']}")
    print(f"Período: {info['period_start'].strftime('%H:%M')} - {info['period_end'].strftime('%H:%M')} ET")
    print(f"Tempo restante: {info['time_remaining']} segundos ({info['time_remaining']//60} minutos)")
    print(f"Próximo slug: {info['next_slug']}\n")
    
    # Simula verificação contínua (você rodaria isso no seu loop principal)
    print(  "Simulando monitoramento contínuo (Ctrl+C para parar)...\n")
    try:
        while True:
            # Verifica se mudou de período
            if manager.should_update():
                info = manager.get_period_info()
                print(f"\n🔄 SLUG ATUALIZADO!")
                print(f"  Novo slug: {info['slug']}")
                print(f"  Período: {info['period_start'].strftime('%H:%M')} - {info['period_end'].strftime('%H:%M')} ET\n")
            
            # Em produção, você checaria isso a cada 10-30 segundos
            time.sleep(10)
            
    except KeyboardInterrupt:
        print("\n\nMonitoramento interrompido.")