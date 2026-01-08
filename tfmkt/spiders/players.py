from tfmkt.spiders.common import BaseSpider
from scrapy.shell import Response
from scrapy.shell import inspect_response
from urllib.parse import unquote, urlparse
import re
import json
from scrapy import Request
from scrapy.utils.response import response_status_message
from twisted.python.failure import Failure


class PlayersSpider(BaseSpider):
    name = 'players'

    # --- NUOVA FUNZIONE HELPER CRUCIALE ---
    def get_info_content(self, response, label_text):
        """Funzione helper per trovare il contenuto in grassetto (il valore)
           dopo la label (il nome del campo). Utilizza normalize-space() per robustezza."""
        return response.xpath(
            f"//span[normalize-space(text())='{label_text}']/following-sibling::span[1]"
        )

    def start_requests(self):
        # player_ids è l'argomento passato con -a player_ids=...
        player_ids = getattr(self, 'player_ids', None)

        if not player_ids:
            # Fallback al comportamento predefinito
            return super().start_requests()

        # Genera le richieste per gli ID specificati
        for player_id in player_ids.split(','):
            player_id = player_id.strip()

            # Costruisci l'URL
            url = f"{self.base_url}/-/profil/spieler/{player_id}"

            cb_kwargs = {
                'base': {
                    'type': 'player',
                    'href': url.replace(self.base_url, ''),
                    'parent': None
                }
            }

            # Add random variation to appear more human-like
            import random
            wait_time = random.randint(800, 2000)
            
            self.logger.info(f"[DEBUG] Starting scrape for player ID: {player_id}, URL: {url}")
            
            yield Request(
                url=url,
                callback=self.parse_details,
                cb_kwargs=cb_kwargs,
                errback=self.handle_error,  # Add error handler
                # CONFIGURAZIONE CRUCIALE PER PLAYWRIGHT
                meta={
                    'playwright': True,
                    'playwright_context': f'context-{player_id}',  # Unique context per player
                    'playwright_context_kwargs': {
                        'ignore_https_errors': True,
                        'locale': 'en-GB',
                        'viewport': {'width': 1920, 'height': 1080},
                        'user_agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'
                    },
                    'playwright_page_methods': [
                        # Add random delay before interacting
                        {'wait_for_timeout': wait_time},
                        # Playwright renderizza il JS per noi
                        {'wait_for_selector': 'div.tm-player-market-value-development__current-value', 'timeout': 30000},  # 30s timeout
                        # Assicurati che i dati siano caricati
                        {'wait_for_selector': 'span.info-table__content--bold', 'timeout': 30000}  # 30s timeout
                    ],
                    'handle_httpstatus_list': [403, 404, 429, 500, 502, 503, 504],  # Handle more HTTP errors
                    'dont_filter': True  # Don't filter duplicate requests during retries
                }
            )

    def parse_details(self, response, base):
        """Extract player details from the main page."""
        
        # Log HTTP status and response details for debugging
        self.logger.info(f"[DEBUG] Parsing player page: {response.url}")
        self.logger.info(f"[DEBUG] HTTP Status: {response.status}")
        self.logger.info(f"[DEBUG] Response headers: {dict(response.headers)}")
        
        # Check if we got blocked (403) or other error
        if response.status == 403:
            self.logger.error(f"[ERROR] HTTP 403 Forbidden - IP may be blocked: {response.url}")
            # Try to extract error message from response body
            error_text = response.text[:500] if hasattr(response, 'text') else str(response.body[:500])
            self.logger.error(f"[ERROR] Response body (first 500 chars): {error_text}")
            return  # Don't yield anything if blocked
        
        if response.status >= 400:
            self.logger.error(f"[ERROR] HTTP {response.status} error for {response.url}")
            error_text = response.text[:500] if hasattr(response, 'text') else str(response.body[:500])
            self.logger.error(f"[ERROR] Response body (first 500 chars): {error_text}")
            return
        
        # Check if page loaded correctly (look for key elements)
        has_player_header = response.xpath("//h1[@class='data-header__headline-wrapper']").get()
        if not has_player_header:
            self.logger.warning(f"[WARNING] Player header not found on page: {response.url}")
            self.logger.warning(f"[WARNING] Page title: {response.xpath('//title/text()').get()}")
            # Check if it's a "Player not found" or similar error page
            page_text = response.text[:1000] if hasattr(response, 'text') else str(response.body[:1000])
            if 'not found' in page_text.lower() or '404' in page_text.lower():
                self.logger.error(f"[ERROR] Player not found (404) on Transfermarkt: {response.url}")
            elif 'access denied' in page_text.lower() or 'blocked' in page_text.lower():
                self.logger.error(f"[ERROR] Access denied or IP blocked: {response.url}")
            else:
                self.logger.error(f"[ERROR] Unexpected page structure. First 500 chars: {page_text[:500]}")

        attributes = {}

        # NOME E NUMERO
        name_element = response.xpath(
            "//h1[@class='data-header__headline-wrapper']")
        
        name_text = self.safe_strip("".join(name_element.xpath("text()").getall()).strip())
        last_name_text = self.safe_strip(name_element.xpath("strong/text()").get())
        number_text = self.safe_strip(name_element.xpath("span/text()").get())
        
        # Log extracted data for debugging
        if not name_text and not last_name_text:
            self.logger.warning(f"[WARNING] Could not extract player name from {response.url}")
        
        attributes["name"] = name_text
        attributes["last_name"] = last_name_text
        attributes["number"] = number_text

        # PLAYER IMAGE
        image_url = response.xpath(
            "//img[@class='data-header__profile-image']/@src").get()
        
        if not image_url:
            self.logger.warning(f"[WARNING] Player image not found for {response.url}")
        
        attributes["image_url"] = image_url

        # --- PLAYER DATA (Utilizzo della funzione helper) ---

        # Name in home country
        name_in_home_country_node = self.get_info_content(
            response, 'Name in home country:')
        attributes['name_in_home_country'] = self.safe_strip(
            name_in_home_country_node.xpath('text()').get())

        # Date of birth/Age
        dob_node = self.get_info_content(response, 'Date of birth/Age:')
        dob_text = dob_node.xpath('.//a/text()').get()
        if dob_text:
            attributes['date_of_birth'] = self.safe_strip(
                dob_text.split('(')[0])
            attributes['age'] = self.safe_strip(
                dob_text.split('(')[-1].strip(')'))
        else:
            attributes['date_of_birth'] = self.safe_strip(
                dob_node.xpath('text()').get())
            attributes['age'] = None

        # Place of birth
        pob_node = self.get_info_content(response, 'Place of birth:')
        attributes['place_of_birth'] = {
            'city': self.safe_strip(pob_node.xpath('.//span/text()').get()),
            'country': pob_node.xpath('.//img/@title').get()
        }

        # Height
        height_node = self.get_info_content(response, 'Height:')
        attributes['height'] = self.safe_strip(
            height_node.xpath('text()').get())

        # Citizenship
        citizenship_node = self.get_info_content(response, 'Citizenship:')
        attributes['citizenship'] = citizenship_node.xpath(
            './/img/@title').getall()
        attributes['citizenship_flags'] = citizenship_node.xpath(
            './/img/@src').getall()
        if not attributes['citizenship']:
            attributes['citizenship'] = [self.safe_strip(t) for t in citizenship_node.xpath(
                './/text()').getall() if self.safe_strip(t)]

        # Position
        position_node = self.get_info_content(response, 'Position:')
        attributes['position'] = self.safe_strip(
            position_node.xpath('text()').get())

        # Foot
        foot_node = self.get_info_content(response, 'Foot:')
        attributes['foot'] = self.safe_strip(foot_node.xpath('text()').get())

        # Player agent
        agent_node = self.get_info_content(response, 'Player agent:')
        attributes['player_agent'] = {
            'href': agent_node.xpath('./a/@href').get(),
            'name': agent_node.xpath('./a/text()').get()
        }

        # Current club
        current_club_node = self.get_info_content(response, 'Current club:')
        club_href = current_club_node.xpath('./a/@href').get()
        club_name = self.safe_strip(current_club_node.xpath('./a[last()]/text()').get())
        # Extract logo - look for img inside any a tag or directly in the span
        club_logo = current_club_node.xpath('.//img/@src').get()
        if not club_logo:
            # Try srcset attribute as fallback
            club_logo = current_club_node.xpath('.//img/@srcset').get()
            if club_logo:
                # srcset might have multiple URLs, take the first one
                club_logo = club_logo.split(',')[0].split(' ')[0]
        
        # If club name is empty, try to extract from href
        if not club_name and club_href:
            # Extract club name from href like "/viking-fk/startseite/verein/239"
            club_name = club_href.split('/')[1].replace('-', ' ').title()
        
        attributes['current_club'] = {
            'href': club_href,
            'name': club_name,
            'logo_url': club_logo
        }

        # Joined (CORRETTO)
        # Look for the specific pattern: span with "Joined:" followed by span with bold class
        joined_text = response.xpath(
            "//span[contains(@class, 'info-table__content--regular') and normalize-space(text())='Joined:']/following-sibling::span[contains(@class, 'info-table__content--bold')]/text()[normalize-space()]"
        ).get()
        if not joined_text:
            # Fallback: try the helper function
            joined_node = self.get_info_content(response, 'Joined:')
            joined_text = joined_node.xpath('text()[normalize-space()]').get()
        attributes['joined'] = self.safe_strip(joined_text)

        # Contract expires
        contract_expires_node = self.get_info_content(
            response, 'Contract expires:')
        attributes['contract_expires'] = self.safe_strip(
            contract_expires_node.xpath('text()').get())

        # Last contract extension.
        last_extension_node = self.get_info_content(
            response, 'Last contract extension:')
        attributes['day_of_last_contract_extension'] = self.safe_strip(
            last_extension_node.xpath('text()').get())

        # Outfitter
        outfitter_node = self.get_info_content(response, 'Outfitter:')
        attributes['outfitter'] = self.safe_strip(
            outfitter_node.xpath('text()').get())

        # Social Media
        social_media_value_node = self.get_info_content(
            response, 'Social-Media:')
        if social_media_value_node:
            attributes['social_media'] = social_media_value_node.xpath(
                './/div[@class="social-media-toolbar__icons"]/a/@href').getall()

        # --- MARKET VALUE (CORRETTO e robusto) ---
        current_market_value_element = response.xpath(
            "//div[@class='tm-player-market-value-development__current-value']")
        current_mv_text = None

        # 1. Prova a prendere il testo dallo span (caso più comune)
        current_mv_text = self.safe_strip(
            current_market_value_element.xpath(".//span/text()").get())

        # 2. Fallback per i giocatori con storico (con <a>)
        if not current_mv_text:
            current_mv_text = self.safe_strip(
                current_market_value_element.xpath("a/text()").get())

        # 3. Fallback finale (testo diretto nel div)
        if not current_mv_text:
            current_mv_text = self.safe_strip(
                current_market_value_element.xpath("./text()").get())

        attributes['current_market_value'] = current_mv_text

        attributes['highest_market_value'] = self.safe_strip(response.xpath(
            "//div[@class='tm-player-market-value-development__max-value']/text()").get())

        # CHIAMATA A parse_market_history
        attributes['market_value_history'] = self.parse_market_history(
            response)

        attributes['code'] = unquote(urlparse(base["href"]).path.split("/")[1])

        # Log success
        player_name = f"{attributes.get('name', '')} {attributes.get('last_name', '')}".strip()
        if player_name:
            self.logger.info(f"[SUCCESS] Successfully scraped player: {player_name} (ID: {attributes.get('code', 'unknown')})")
        else:
            self.logger.error(f"[ERROR] Failed to extract player name from {response.url}")
            # Log all extracted attributes for debugging
            self.logger.error(f"[ERROR] Extracted attributes: {attributes}")
        
        # Check if we have minimum required data
        if not attributes.get('name') and not attributes.get('last_name'):
            self.logger.error(f"[ERROR] Missing critical player data. Not yielding result for {response.url}")
            return
        
        yield {
            **base,
            **attributes
        }

    # --- FUNZIONE parse_market_history CORRETTA E ROBUSTA ---
    def parse_market_history(self, response: Response):
        """
        Parse player's market history from the graph using a robust regex for the 'series' data
        """
        import json
        import re

        # Cerca l'intero blocco JavaScript che contiene i dati del grafico Highcharts
        script_content = response.xpath(
            "//script[contains(., 'Highcharts.chart')]/text()").get()

        if not script_content:
            self.logger.warning(
                "Failed to find Highcharts script for market value history in %s", response.url)
            return None

        # Pattern che estrae l'array di dati all'interno di 'series'
        pattern = re.compile(
            r'series\:\s*\[\s*\{\s*name\:\s*\'[^\']+\'\s*,\s*color\:\s*\'[^\']+\'\s*,\s*data\:\s*(\[.*?\])\s*\}\s*\]', re.DOTALL)

        match = pattern.search(script_content)

        if match:
            # Estrae l'array di dati e converte il JS in un formato JSON valido
            data_string = match.group(1).replace(
                "'", '"').replace("new Date(", '').replace(")", '')

            try:
                # Carica la stringa pulita come lista Python
                data_list = json.loads(data_string)
                return data_list

            except Exception as err:
                self.logger.warning(
                    "Failed to parse market value JSON from %s: %s", response.url, err)
                return None

        self.logger.warning(
            "Failed to match series data pattern in %s", response.url)
        return None
    
    def handle_error(self, failure):
        """Handle errors during request processing"""
        request = failure.request
        self.logger.error(f"[ERROR] Request failed: {request.url}")
        
        if failure.check(TimeoutError):
            self.logger.error(f"[ERROR] Timeout error for {request.url}")
        elif failure.check(Exception):
            error_msg = str(failure.value)
            self.logger.error(f"[ERROR] Exception: {error_msg}")
            
            # Check for common error patterns
            if '403' in error_msg or 'Forbidden' in error_msg:
                self.logger.error(f"[ERROR] HTTP 403 - IP may be blocked")
            elif '429' in error_msg or 'Too Many Requests' in error_msg:
                self.logger.error(f"[ERROR] HTTP 429 - Rate limit exceeded")
            elif 'timeout' in error_msg.lower():
                self.logger.error(f"[ERROR] Request timeout - page took too long to load")
        
        # Log failure details
        self.logger.error(f"[ERROR] Failure type: {type(failure.value)}")
        self.logger.error(f"[ERROR] Failure traceback: {failure.getTraceback()}")
        
        return None  # Don't yield anything on error
